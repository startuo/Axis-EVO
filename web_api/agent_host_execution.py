"""Host-controlled, credential-scrubbed command execution with tiered permissions.

Never used as a silent fallback when Docker mode is configured. Only executes when
the user explicitly opts a workspace into `mode: 'host'`.
"""
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from uuid import uuid4

from .agent_execution import MAX_OUTPUT, encode_stdin, validate_argv
from .process_environment import child_environment
from .schemas import ApiError, no_redirected_parents

_SAFE_DEV_ENV_KEYS = (
    'USERPROFILE',
    'HOME',
    'APPDATA',
    'LOCALAPPDATA',
    'GOPATH',
    'CARGO_HOME',
    'RUSTUP_HOME',
    'NODE_ENV',
    'NPM_CONFIG_CACHE',
    'PIP_CACHE_DIR',
    'LANG',
    'LC_ALL',
    'TERM',
)
_SECRET_KEY_RE = re.compile(
    r'(?i)(?:KEY|TOKEN|SECRET|PASS(?:WORD|WD)?|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE|'
    r'OPENAI|ANTHROPIC|DEEPSEEK|GEMINI|CLAUDE|GITHUB|GITLAB|AWS_|AZURE_|GCP_|GOOGLE_API|'
    r'HF_|HUGGINGFACE|STRIPE_|SENTRY_|DATABASE_URL|NPM_CONFIG__AUTH)'
)
_CMD_BATCH_META_RE = re.compile(r'[&|<>^%!\r\n]')
_SHELL_EXECUTABLES = frozenset((
    'cmd', 'powershell', 'pwsh', 'bash', 'sh', 'zsh', 'fish', 'wsl', 'csh', 'tcsh', 'dash',
))
_HIGH_RISK_EXECUTABLES = _SHELL_EXECUTABLES | frozenset((
    'rm', 'del', 'erase', 'rmdir', 'rd', 'format', 'diskpart', 'reg', 'regedit', 'schtasks',
    'sc', 'net', 'netsh', 'icacls', 'takeown', 'chmod', 'chown', 'sudo', 'runas', 'su',
    'curl', 'wget', 'ssh', 'scp', 'sftp', 'ftp', 'telnet', 'nc', 'ncat', 'pip', 'pip3',
    'uv', 'winget', 'choco', 'scoop', 'msiexec', 'taskkill', 'kill', 'shutdown', 'reboot',
))
_AUTO_PYTHON_MODULES = frozenset((
    'pytest', 'unittest', 'py_compile', 'compileall', 'mypy', 'flake8',
))
_AUTO_NPM_SCRIPTS = frozenset((
    'test', 'typecheck', 'lint', 'check', 'build', 'verify', 'test:unit', 'test:ci',
))
_AUTO_GIT_SUBCOMMANDS = frozenset((
    'status', 'diff', 'log', 'branch', 'rev-parse', 'show', 'ls-files', 'describe', '--version',
))
_BLOCKED_GIT_FLAGS = frozenset((
    '-c', '-C', '--git-dir', '--work-tree', '--exec-path', '--ext-diff', '--textconv', '--output',
))
_AUTO_ALLOWED_EXAMPLES = (
    'pytest',
    'python -m pytest',
    'python -m unittest',
    'npm test',
    'npm run typecheck',
    'npx vitest run',
    'cargo test',
    'go test',
    'git status',
)


def _fail(code, message, status=400):
    raise ApiError(code, message, status)


def _exe_stem(program):
    name = Path(program).name.lower()
    for suffix in ('.exe', '.cmd', '.bat', '.com'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def _has_unsafe_arg_for_auto(args):
    for arg in args:
        if _CMD_BATCH_META_RE.search(arg):
            return True
        normalized = arg.replace('\\', '/')
        if normalized.startswith('//'):
            return True
        if any(part == '..' for part in normalized.split('/')):
            return True
        if re.match(r'^[A-Za-z]:', arg):
            return True
    return False


def classify_host_command(argv):
    """Classify a host command into auto-allowed verification vs explicit approval."""
    validate_argv(argv)
    program = argv[0]
    args = argv[1:]
    stem = _exe_stem(program)

    if '/' in program or '\\' in program or ':' in program:
        return {
            'tier': 'approval',
            'risk': 'high',
            'reason': '自定义路径可执行文件需人工确认后执行。',
        }
    if stem in _SHELL_EXECUTABLES:
        return {
            'tier': 'approval',
            'risk': 'high',
            'reason': 'Shell 解释器可执行任意复合命令，必须人工审批。',
        }
    if _has_unsafe_arg_for_auto(args):
        return {
            'tier': 'approval',
            'risk': 'high',
            'reason': '参数包含越界路径、盘符或特殊控制字符，必须人工审批。',
        }

    # Strict read-only / test / lint / typecheck / build allowlist.
    if stem == 'pytest':
        if any(a in ('-o', '--override-ini') or a.startswith(('-o=', '--override-ini=')) for a in args):
            return {'tier': 'approval', 'risk': 'medium', 'reason': '覆盖 pytest 配置需人工审批。'}
        return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读/测试验证命令。'}

    if stem in ('python', 'python3', 'py'):
        if args in (['--version'], ['-V']):
            return {'tier': 'auto', 'risk': 'low', 'reason': '白名单版本查询命令。'}
        if len(args) >= 2 and args[0] == '-m':
            module = args[1]
            if module in _AUTO_PYTHON_MODULES:
                return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单 Python 验证模块（{module}）。'}
            if module == 'ruff' and len(args) >= 3 and args[2] == 'check' and '--fix' not in args:
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读 Ruff 静态检查。'}
        return {
            'tier': 'approval',
            'risk': 'high' if any(a in ('-c', '-m') for a in args[:1]) else 'medium',
            'reason': '非白名单 Python 脚本或内联代码执行需人工审批。',
        }

    if stem == 'node':
        if args in (['--version'], ['-v']):
            return {'tier': 'auto', 'risk': 'low', 'reason': '白名单版本查询命令。'}
        return {'tier': 'approval', 'risk': 'high', 'reason': '直接执行 Node.js 脚本需人工审批。'}

    if stem in ('npm', 'pnpm', 'yarn'):
        if args in (['--version'], ['-v']):
            return {'tier': 'auto', 'risk': 'low', 'reason': '白名单版本查询命令。'}
        if args and args[0] == 'test':
            return {'tier': 'auto', 'risk': 'low', 'reason': '白名单测试脚本。'}
        if len(args) >= 2 and args[0] == 'run' and args[1] in _AUTO_NPM_SCRIPTS:
            return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单项目验证脚本（{args[1]}）。'}
        high = bool(args and args[0] in ('install', 'i', 'add', 'remove', 'uninstall', 'publish', 'login', 'exec', 'dlx'))
        return {
            'tier': 'approval',
            'risk': 'high' if high else 'medium',
            'reason': '包管理变更或自定义脚本需人工审批。',
        }

    if stem == 'npx':
        if args:
            tool = args[0].lower()
            rest = args[1:]
            if tool == 'tsc' and ('--noEmit' in rest or '--version' in rest):
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单 TypeScript 类型检查。'}
            if tool == 'vitest' and rest and rest[0] == 'run':
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单 Vitest 单次测试。'}
            if tool == 'eslint' and '--fix' not in rest:
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读 ESLint 检查。'}
            if tool == 'prettier' and '--check' in rest:
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读 Prettier 格式检查。'}
            if tool == 'biome' and rest and rest[0] == 'check' and '--write' not in rest:
                return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读 Biome 检查。'}
        return {'tier': 'approval', 'risk': 'high', 'reason': '通过 npx 执行非常规工具需人工审批。'}

    if stem == 'tsc' and ('--noEmit' in args or '--version' in args):
        return {'tier': 'auto', 'risk': 'low', 'reason': '白名单 TypeScript 类型检查。'}

    if stem == 'vitest' and (args in (['--version'], ['-v']) or (args and args[0] == 'run')):
        return {'tier': 'auto', 'risk': 'low', 'reason': '白名单 Vitest 单次测试。'}

    if stem == 'cargo' and args and args[0] in ('check', 'test', 'clippy', '--version'):
        return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单 Cargo 验证命令（{args[0]}）。'}

    if stem == 'go' and args and args[0] in ('test', 'vet', 'version'):
        return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单 Go 验证命令（{args[0]}）。'}

    if stem == 'dotnet' and args and args[0] in ('test', 'build', '--version'):
        return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单 .NET 验证命令（{args[0]}）。'}

    if stem in ('rg', 'findstr'):
        if stem == 'rg' and any(a == '--pre' or a.startswith('--pre=') or a == '--pre-glob' for a in args):
            return {'tier': 'approval', 'risk': 'high', 'reason': 'rg 预处理器参数可执行外部命令，需人工审批。'}
        return {'tier': 'auto', 'risk': 'low', 'reason': '白名单只读文本检索命令。'}

    if stem == 'git':
        if not args:
            return {'tier': 'approval', 'risk': 'medium', 'reason': '不完整的 git 命令需人工审批。'}
        if any(a in _BLOCKED_GIT_FLAGS or a.startswith(('--git-dir=', '--work-tree=', '--exec-path=', '--output=')) for a in args):
            return {'tier': 'approval', 'risk': 'high', 'reason': '包含仓库路径重定向或配置注入参数的 git 命令需人工审批。'}
        if args[0] in _AUTO_GIT_SUBCOMMANDS:
            if args[0] == 'branch' and any(a in ('-d', '-D', '-m', '-M', '-f', '--delete', '--move') for a in args[1:]):
                return {'tier': 'approval', 'risk': 'high', 'reason': '修改或删除分支的 git 命令需人工审批。'}
            return {'tier': 'auto', 'risk': 'low', 'reason': f'白名单只读 Git 查询（git {args[0]}）。'}
        return {'tier': 'approval', 'risk': 'high', 'reason': f'非只读 Git 操作（git {args[0]}）需人工审批。'}

    if stem in _HIGH_RISK_EXECUTABLES:
        return {'tier': 'approval', 'risk': 'high', 'reason': f'高风险系统、网络或包管理命令（{stem}）必须人工审批。'}
    return {'tier': 'approval', 'risk': 'medium', 'reason': '非白名单本机命令，需用户明确批准后执行。'}


def is_auto_allowed_host_command(argv):
    return classify_host_command(argv)['tier'] == 'auto'


def build_host_environment(workspace_root, credential_envs=()):
    """Build a scrubbed, Windows-safe child environment without local API keys/secrets."""
    env = child_environment()
    blocked_names = {name.upper() for name in credential_envs if name}
    secret_values = {
        value for name in credential_envs
        if name and (value := os.environ.get(name)) and len(value) >= 4
    }
    for key in _SAFE_DEV_ENV_KEYS:
        if key.upper() in blocked_names or _SECRET_KEY_RE.search(key):
            continue
        value = os.environ.get(key)
        if value is not None and value not in secret_values:
            env[key] = value

    # Preserve non-secret PATH entries and prepend workspace venv + current non-Store Python dir.
    path_parts = []
    venv_bin = Path(workspace_root) / '.venv' / ('Scripts' if os.name == 'nt' else 'bin')
    if venv_bin.is_dir():
        try:
            no_redirected_parents(venv_bin)
            path_parts.append(str(venv_bin))
        except (ApiError, OSError):
            pass
    py_dir = str(Path(sys.executable).resolve().parent)
    if py_dir and py_dir not in path_parts:
        path_parts.append(py_dir)
    existing_path = env.get('PATH') or os.environ.get('PATH', '')
    if existing_path:
        path_parts.append(existing_path)
    env['PATH'] = os.pathsep.join(path_parts)
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    env['NO_COLOR'] = '1'
    env['CI'] = '1'

    # Final defensive sweep: strip any secret-looking keys or matching credential values.
    cleaned = {}
    for key, value in env.items():
        if key.upper() in blocked_names or _SECRET_KEY_RE.search(key):
            continue
        if value in secret_values:
            continue
        cleaned[key] = value
    return cleaned


def _resolve_executable(program, workspace_root, env):
    stem = _exe_stem(program)
    if stem in ('python', 'python3', 'py') and '/' not in program and '\\' not in program and ':' not in program:
        venv_py = Path(workspace_root) / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        if venv_py.is_file():
            try:
                no_redirected_parents(venv_py)
                return str(venv_py)
            except (ApiError, OSError):
                pass
        return sys.executable
    resolved = shutil.which(program, path=env.get('PATH'))
    if resolved and os.name == 'nt' and 'windowsapps' in resolved.lower() and stem in ('python', 'python3'):
        return sys.executable
    if not resolved:
        _fail('HOST_COMMAND_NOT_FOUND', f'在本机环境中找不到可执行程序：{program}。', 404)
    return resolved


def _terminate_tree(process):
    try:
        if os.name == 'nt':
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(process.pid)],
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=5)
        return True
    except (subprocess.TimeoutExpired, OSError):
        return False


class HostCommandRunner:
    """Controlled direct host execution inside an explicitly authorized workspace."""

    def status(self):
        return {
            'available': True,
            'platform': sys.platform,
            'pythonExecutable': Path(sys.executable).name,
            'policyMode': 'tiered',
            'autoAllowedExamples': list(_AUTO_ALLOWED_EXAMPLES),
        }

    def run(self, workspace_root, argv, *, timeout=60, stdin_text=None, cancelled=lambda: False,
            on_prepared=None, credential_envs=()):
        validate_argv(argv)
        stdin_bytes = b'' if stdin_text is None else encode_stdin(stdin_text)
        if type(timeout) is not int or not 1 <= timeout <= 120:
            _fail('EXECUTION_TIMEOUT', '单次命令时限须为 1 至 120 秒。')
        root = Path(workspace_root)
        no_redirected_parents(root)
        if not root.is_dir():
            _fail('WORKSPACE_ROOT_INVALID', '工作区目录不可用。', 409)

        env = build_host_environment(root, credential_envs=credential_envs)
        resolved = _resolve_executable(argv[0], root, env)
        if os.name == 'nt' and resolved.lower().endswith(('.cmd', '.bat')):
            if any(_CMD_BATCH_META_RE.search(arg) for arg in argv[1:]):
                _fail('EXECUTION_ARGUMENTS', 'Windows 批处理命令参数不能包含特殊壳控制字符。', 400)

        execution_id = 'host_' + uuid4().hex
        if on_prepared is not None:
            on_prepared({'executionId': execution_id, 'engine': 'HOST_CONTROLLED', 'argv': list(argv)})

        creationflags = 0
        popen_kwargs = {}
        if os.name == 'nt':
            creationflags = (
                getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
                | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            )
            popen_kwargs['creationflags'] = creationflags
        else:
            popen_kwargs['start_new_session'] = True

        started = time.monotonic()
        deadline = started + timeout
        try:
            process = subprocess.Popen(
                [resolved, *argv[1:]],
                cwd=str(root),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                shell=False,
                **popen_kwargs,
            )
        except FileNotFoundError:
            _fail('HOST_COMMAND_NOT_FOUND', f'无法启动可执行程序：{argv[0]}。', 404)
        except OSError:
            _fail('HOST_EXECUTION_UNAVAILABLE', '本机命令启动失败。', 500)

        output = bytearray()
        truncated = [False]

        def _drain():
            try:
                while True:
                    chunk = process.stdout.read(4096)
                    if not chunk:
                        break
                    remaining = MAX_OUTPUT - len(output)
                    if remaining > 0:
                        output.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated[0] = True
            except OSError:
                pass
            finally:
                try:
                    process.stdout.close()
                except OSError:
                    pass

        reader = threading.Thread(target=_drain, daemon=True)
        reader.start()

        try:
            if process.stdin is not None:
                if stdin_bytes:
                    try:
                        process.stdin.write(stdin_bytes)
                        process.stdin.flush()
                    except (BrokenPipeError, OSError):
                        pass
                try:
                    process.stdin.close()
                except OSError:
                    pass

            status = 'SUCCESS'
            while process.poll() is None:
                if cancelled():
                    status = 'CANCELLED' if _terminate_tree(process) else 'UNKNOWN'
                    break
                if time.monotonic() >= deadline:
                    status = 'TIMED_OUT' if _terminate_tree(process) else 'UNKNOWN'
                    break
                time.sleep(0.05)
        except Exception:
            _terminate_tree(process)
            status = 'UNKNOWN'

        reader.join(timeout=2.0)
        duration_ms = round((time.monotonic() - started) * 1000, 2)
        exit_code = process.returncode if status == 'SUCCESS' else None
        return {
            'status': status,
            'exitCode': exit_code,
            'stdout': bytes(output).decode('utf-8', errors='replace'),
            'outputTruncated': truncated[0],
            'durationMs': duration_ms,
            'engine': 'HOST_CONTROLLED',
            'trust': 'UNTRUSTED_COMMAND_OUTPUT',
        }
