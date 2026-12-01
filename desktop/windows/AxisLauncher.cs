using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace AxisEvo.Desktop
{
    internal sealed class Launcher : Form
    {
        private static readonly Regex ReadyLine = new Regex(
            @"\AAXIS_READY (http://127\.0\.0\.1:([0-9]{1,5})/#/agent)\z");
        private static readonly Regex UpdateLine = new Regex(
            @"\AAXIS_APPLY_UPDATE ([a-f0-9]{64}) (Axis-Evo-[0-9]+\.[0-9]+\.[0-9]+-Preview-M[0-9]+(?:\.[0-9]+)?-Setup\.exe)\z");
        private static readonly Regex HandoffName = new Regex(@"\Ahandoff-[0-9a-fA-F]{32}\.exe\z");
        private const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\AxisEvoPreview";
        private readonly string statePath;
        private readonly string feedUrl;
        private readonly string installedDir;
        private readonly string installedVersion;
        private readonly bool silentUpdates;
        private readonly bool openOnStartup;
        private readonly Label status = new Label();
        private readonly Button open = new Button();
        private readonly System.Windows.Forms.Timer startup = new System.Windows.Forms.Timer();
        private Process runtime;
        private string workbench;
        private string updateName;
        private string updateHash;

        [STAThread]
        private static void Main(string[] args)
        {
            string profile = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (String.IsNullOrEmpty(profile) || !Path.IsPathRooted(profile))
            {
                MessageBox.Show("无法定位当前用户的 LocalAppData。", "Axis-Evo");
                return;
            }
            string state = Path.GetFullPath(Path.Combine(profile, "Axis-Evo", "Preview"));
            if (Array.IndexOf(args, "--update-handoff") == 0)
            {
                RunUpdateHandoff(state, args);
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var launcher = new Launcher(state, args);
            byte[] hash;
            using (var sha = SHA256.Create())
                hash = sha.ComputeHash(Encoding.UTF8.GetBytes(state.ToUpperInvariant()));
            using (var singleton = new Mutex(false, @"Local\AxisEvo-" + BitConverter.ToString(hash)))
            {
                bool owns;
                try { owns = singleton.WaitOne(0); }
                catch (AbandonedMutexException) { owns = true; }
                if (!owns)
                {
                    MessageBox.Show("Axis-Evo 已在运行。请使用已有的启动窗口打开工作台。", "Axis-Evo");
                    return;
                }
                try
                {
                    CleanOldHandoffs(state);
                    Application.Run(launcher);
                }
                finally { singleton.ReleaseMutex(); }
            }
            launcher.InstallDownloadedUpdate();
            launcher.Dispose();
        }

        private static void CleanOldHandoffs(string state)
        {
            string updates = Path.Combine(state, "updates");
            try
            {
                var parents = new Stack<string>();
                for (string part = updates; !String.IsNullOrEmpty(part); part = Path.GetDirectoryName(part))
                    parents.Push(part);
                foreach (string part in parents)
                    if ((File.GetAttributes(part) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != FileAttributes.Directory)
                        return;

                foreach (string path in Directory.EnumerateFiles(updates, "handoff-*.exe"))
                {
                    if (!HandoffName.IsMatch(Path.GetFileName(path))) continue;
                    try
                    {
                        if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) == 0)
                            File.Delete(path);
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private Launcher(string state, string[] args)
        {
            statePath = state;
            openOnStartup = Array.IndexOf(args, "--no-open") == -1;
            silentUpdates = Array.IndexOf(args, "--silent-updates") >= 0;
            installedDir = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
            installedVersion = Release.Version;
            int feedIndex = Array.IndexOf(args, "--feed-url");
            if (feedIndex >= 0 && feedIndex + 1 < args.Length)
            {
                feedUrl = args[feedIndex + 1];
                // Only the explicit offline test entry can drive an installation registered by a legacy launcher.
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(UninstallKey))
                {
                    if (key != null && (key.GetValue("DisplayVersion") as string) == "0.1.0 Preview M9.5")
                    {
                        string path = key.GetValue("InstallLocation") as string;
                        if (!String.IsNullOrEmpty(path) && Path.IsPathRooted(path) && File.Exists(Path.Combine(path, "Axis-Evo.exe")))
                        {
                            installedDir = Path.GetFullPath(path);
                            installedVersion = "0.1.0 Preview M9.5";
                        }
                    }
                }
            }
            Text = "Axis-Evo " + Release.Version;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleMode = AutoScaleMode.Font;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            ClientSize = new Size(420, 166);

            status.SetBounds(20, 20, 380, 68);
            status.Text = "正在启动本地工作台…";
            open.SetBounds(20, 110, 130, 32);
            open.Text = "打开工作台";
            open.Enabled = false;
            open.Click += delegate { OpenWorkbench(); };
            var quit = new Button { Text = "退出 Axis-Evo" };
            quit.SetBounds(270, 110, 130, 32);
            quit.Click += delegate { Close(); };
            Controls.AddRange(new Control[] { status, open, quit });
            startup.Interval = 30000;
            startup.Tick += delegate
            {
                startup.Stop();
                if (workbench == null)
                {
                    status.Text = "启动超时。请查看当前用户 Axis-Evo/Preview 下的 startup.log。";
                    StopRuntime();
                }
            };
            Shown += delegate { StartRuntime(); };
            FormClosing += delegate { startup.Stop(); StopRuntime(); };
        }

        private void StartRuntime()
        {
            string install = AppDomain.CurrentDomain.BaseDirectory;
            try
            {
                Directory.CreateDirectory(statePath);
                var config = new ProcessStartInfo
                {
                    FileName = Path.Combine(install, "runtime", "python.exe"),
                    Arguments = "-B -X utf8 -m examples.windows_preview " + WindowsArguments.Quote(statePath)
                        + (feedUrl == null ? "" : " --feed-url " + WindowsArguments.Quote(feedUrl)
                        + " --installed-version " + WindowsArguments.Quote(installedVersion)),
                    WorkingDirectory = Path.Combine(install, "app"),
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8
                };
                var child = new Process { StartInfo = config, EnableRaisingEvents = true };
                child.OutputDataReceived += (sender, evt) =>
                {
                    if (evt.Data != null) OnUi(() => AcceptControl(child, evt.Data));
                };
                child.ErrorDataReceived += (sender, evt) =>
                {
                    if (evt.Data != null) OnUi(() => LogStartup(child, evt.Data));
                };
                child.Exited += delegate
                {
                    OnUi(delegate
                    {
                        if (runtime != child) return;
                        startup.Stop();
                        open.Enabled = false;
                        status.Text = "本地工作台已停止。启动失败时，请查看 startup.log。";
                        workbench = null;
                    });
                };
                runtime = child;
                if (!child.Start()) throw new InvalidOperationException("Runtime did not start");
                child.BeginOutputReadLine();
                child.BeginErrorReadLine();
                startup.Start();
            }
            catch (Exception error)
            {
                LogStartup(runtime, error.GetType().Name);
                StopRuntime();
                status.Text = "无法启动本地工作台。请查看当前用户 Axis-Evo/Preview 下的 startup.log。";
            }
        }

        private void LogStartup(Process child, string line)
        {
            if (runtime != child || workbench != null) return;
            try
            {
                string path = Path.Combine(statePath, "startup.log");
                if (!File.Exists(path) || new FileInfo(path).Length < 65536)
                    File.AppendAllText(path, DateTime.UtcNow.ToString("O") + " " + line + "\n", Encoding.UTF8);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private void OnUi(Action call)
        {
            try { if (IsHandleCreated && !IsDisposed) BeginInvoke(call); }
            catch (InvalidOperationException) { }
        }

        private void AcceptReady(Process child, string line)
        {
            if (runtime != child || child.HasExited || workbench != null) return;
            Match match = ReadyLine.Match(line);
            int port;
            if (!match.Success || !Int32.TryParse(match.Groups[2].Value, out port) || port < 1 || port > 65535)
                return;
            startup.Stop();
            workbench = match.Groups[1].Value;
            status.Text = "工作台已就绪。关闭此窗口会停止本地服务。";
            open.Enabled = true;
            if (openOnStartup) OpenWorkbench();
        }

        private void AcceptControl(Process child, string line)
        {
            if (runtime != child || child.HasExited) return;
            Match match = UpdateLine.Match(line);
            if (!match.Success)
            {
                AcceptReady(child, line);
                return;
            }
            try
            {
                using (OpenVerifiedUpdate(statePath, installedDir, match.Groups[2].Value, match.Groups[1].Value)) { }
                if (!StopRuntime(true)) throw new IOException("Runtime did not exit cleanly");
                updateName = match.Groups[2].Value;
                updateHash = match.Groups[1].Value;
                Close();
            }
            catch (IOException) { status.Text = "更新未启动。请重新打开 Axis-Evo 后检查安装包。"; }
            catch (UnauthorizedAccessException) { status.Text = "没有访问更新包的权限。"; }
        }

        private static FileStream OpenVerifiedUpdate(string state, string install, string name, string expected)
        {
            string path = Path.Combine(state, "updates", name);
            foreach (string candidate in new[] { path, install })
            {
                string part = candidate;
                while (!String.IsNullOrEmpty(part))
                {
                    if ((File.GetAttributes(part) & FileAttributes.ReparsePoint) != 0)
                        throw new IOException("Redirected update path");
                    part = Path.GetDirectoryName(part);
                }
            }
            var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            try
            {
                if (file.Length == 0 || file.Length > 128L * 1024 * 1024) throw new IOException("Invalid installer size");
                using (var sha = SHA256.Create())
                    if (BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant() != expected)
                        throw new IOException("Installer hash mismatch");
                return file;
            }
            catch { file.Dispose(); throw; }
        }

        private void InstallDownloadedUpdate()
        {
            if (updateName == null) return;
            try
            {
                using (OpenVerifiedUpdate(statePath, installedDir, updateName, updateHash))
                {
                    // The copy runs outside the install directory. It waits until this executable's image is unloaded.
                    string runner = Path.Combine(statePath, "updates", "handoff-" + Guid.NewGuid().ToString("N") + ".exe");
                    File.Copy(Application.ExecutablePath, runner, false);
                    Process.Start(new ProcessStartInfo(runner)
                    {
                        Arguments = String.Join(" ", Array.ConvertAll(new[] { "--update-handoff", Process.GetCurrentProcess().Id.ToString(),
                            installedDir, updateName, updateHash, silentUpdates ? "silent" : "guided",
                            openOnStartup ? "open" : "no-open" }, WindowsArguments.Quote)),
                        UseShellExecute = false
                    }).Dispose();
                }
            }
            catch (Exception error) { RecordUpdateFailure(statePath, error); }
        }

        private static void RunUpdateHandoff(string state, string[] args)
        {
            int parent;
            if (args.Length != 7 || !Int32.TryParse(args[1], out parent) || parent <= 0
                || !Path.IsPathRooted(args[2]) || !UpdateLine.IsMatch("AXIS_APPLY_UPDATE " + args[4] + " " + args[3])
                || !String.Equals(Path.GetDirectoryName(Application.ExecutablePath), Path.Combine(state, "updates"), StringComparison.OrdinalIgnoreCase))
                return;
            try
            {
                Process source;
                try { source = Process.GetProcessById(parent); }
                catch (ArgumentException) { source = null; } // It already exited before the helper started.
                if (source != null)
                    using (source)
                        if (!source.WaitForExit(15000)) throw new IOException("Launcher did not exit");
                string installDir = Path.GetFullPath(args[2]);
                bool silent = args[5] == "silent";
                Process installer;
                using (OpenVerifiedUpdate(state, installDir, args[3], args[4]))
                    installer = Process.Start(new ProcessStartInfo(Path.Combine(state, "updates", args[3]))
                    {
                        Arguments = (silent ? "/S " : "") + "/D=" + installDir.TrimEnd('\\'),
                        UseShellExecute = false
                    });
                using (installer)
                {
                    if (!silent) return;
                    installer.WaitForExit();
                    if (installer.ExitCode != 0) throw new IOException("Setup did not finish");
                    Process.Start(new ProcessStartInfo(Path.Combine(installDir, "Axis-Evo.exe"))
                    {
                        Arguments = args[6] == "open" ? "" : "--no-open",
                        UseShellExecute = false
                    }).Dispose();
                }
            }
            catch (Exception error) { RecordUpdateFailure(state, error); }
        }

        private static void RecordUpdateFailure(string state, Exception error)
        {
            File.AppendAllText(Path.Combine(state,"update.log"),
                DateTime.UtcNow.ToString("O") + " UPDATER_LAUNCH_FAILED " + error.GetType().Name + "\n", Encoding.UTF8);
        }

        private void OpenWorkbench()
        {
            if (workbench == null) return;
            try { Process.Start(new ProcessStartInfo(workbench) { UseShellExecute = true }); }
            catch (Exception)
            {
                status.Text = "浏览器未能打开。请在浏览器中访问 " + workbench;
            }
        }

        private bool StopRuntime(bool requireGraceful = false)
        {
            Process child = runtime;
            if (child == null) return true;
            bool exited = false;
            try
            {
                if (!child.HasExited) child.StandardInput.Close();
                if (!child.WaitForExit(8000) && !requireGraceful)
                {
                    child.Kill();
                    child.WaitForExit(2000);
                }
                exited = child.HasExited;
                return exited && (!requireGraceful || child.ExitCode == 0);
            }
            catch (InvalidOperationException) { return false; }
            catch (System.ComponentModel.Win32Exception) { return false; }
            finally
            {
                if (exited || !requireGraceful)
                {
                    runtime = null;
                    child.Dispose();
                }
            }
        }
    }
}
