"""Launch the opt-in Web Workbench and compose its configured runtime."""
import argparse
from pathlib import Path
import socket
import sqlite3

from .read_facade import ReadFacade
from .schemas import ApiError, WorkbenchConfig
from .workbench_http import WorkbenchServer


def main(argv=None):
    parser = argparse.ArgumentParser(description="Axis-Evo read-only local Web Workbench")
    parser.add_argument("--config", type=Path, help="Explicit local project JSON; never publish credentials")
    parser.add_argument("--runtime-config", type=Path, help="Explicit opt-in runtime configuration; backend credential references only")
    parser.add_argument("--legacy-runtime", action="store_true", help="Eagerly prepare configured older Runtime services")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--web-root", type=Path, default=Path("web/dist"), help="Built frontend assets only")
    parser.add_argument('--api-only', action='store_true', help='Explicit API-only mode for the Vite development proxy')
    parser.add_argument('--open-browser', action='store_true', help='Open the ordinary local Workbench URL')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if args.legacy_runtime and not args.runtime_config:
        parser.error("--legacy-runtime requires --runtime-config")
    if args.open_browser and (args.api_only or not args.runtime_config):
        parser.error('--open-browser requires a Runtime configuration and built frontend; API-only mode has no launch page')
    bound = runtime = credentials = None
    try:
        from .runtime_storage import require_frontend, require_existing_runtime, require_sqlite_compatibility
        config = WorkbenchConfig.from_file(args.config) if args.config else WorkbenchConfig()
        root = None if args.api_only else require_frontend(args.web_root)
        if config.projects:
            require_sqlite_compatibility()
        if args.runtime_config:
            from .runtime_config import RuntimeConfig
            from .provider_store import ProviderStore
            from .runtime_service import RuntimeService
            from .runtime_http import RuntimeServer
            runtime_config = RuntimeConfig.from_file(args.runtime_config, config)
            from .provider_credentials import BackendCredentials
            credentials = BackendCredentials(runtime_config)
            runtime_config = credentials.config
            require_existing_runtime(runtime_config, config)
        # Reserve the actual listening socket before any coordinator recovery
        # facts or descriptor writes; do not check-and-close a racy probe socket.
        bound = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        bound.bind(('127.0.0.1', args.port))
        if args.runtime_config:
            runtime = RuntimeService(runtime_config, config, ProviderStore(runtime_config, initialize=False))
            server = RuntimeServer(("127.0.0.1", args.port), ReadFacade(config), runtime,
                                   web_root=root, bound_socket=bound, credential_manager=credentials,
                                   legacy_runtime=args.legacy_runtime)
        else:
            server = WorkbenchServer(("127.0.0.1", args.port), ReadFacade(config), web_root=root, bound_socket=bound)
        bound = None  # Server now owns the reserved socket.
    except BaseException as error:
        try:
            if bound is not None:
                bound.close()
            if runtime is not None:
                runtime.close(wait=False)
        finally:
            if credentials is not None:
                credentials.close()
        if isinstance(error,(ApiError, OSError, ValueError, sqlite3.Error)):
            parser.error("Prepared storage, compatible SQLite, built frontend and an available loopback port are required; see docs/RELEASE_OPERATIONS.md")
        raise
    print(f"Axis-Evo local bridge: {server.origin}; configured projects: {len(config.projects)}")
    if args.runtime_config:
        print(f"Workbench ready: {server.origin}")
    if args.open_browser:
        import webbrowser
        try:
            opened = webbrowser.open(server.origin, new=2)
        except Exception:
            opened = False
        print('Local browser requested.' if opened else f'Browser launch unavailable. Open {server.origin} in a local browser.')
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.server_close()
        finally:
            if credentials is not None:
                credentials.close()


if __name__ == "__main__":
    main()
