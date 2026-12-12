using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.CompilerServices;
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
            @"\AAXIS_APPLY_UPDATE ([a-f0-9]{64}) (Axis-Evo-(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})(?:-Preview-M[0-9]+(?:\.[0-9]+)?|-Preview-(?:0|[1-9][0-9]{0,4})|-preview\.(?:0|[1-9][0-9]{0,4}))?-Setup\.exe)\z");
        private static readonly Regex HandoffName = new Regex(@"\Ahandoff-[0-9a-fA-F]{32}\.exe\z");
        private const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\AxisEvoPreview";
        private readonly string statePath;
        private readonly string feedUrl;
        private readonly string installedDir;
        private readonly string installedVersion;
        private readonly bool silentUpdates;
        private readonly bool openOnStartup;
        private readonly Button open = new Button();
        private readonly System.Windows.Forms.Timer startup = new System.Windows.Forms.Timer();
        private readonly DesktopWindowState windowState;
        private readonly SplashAssets splash;
        private readonly NotifyIcon tray;
        private readonly bool browserFallback;
        private WorkbenchHost host;
        private bool quitting;
        private bool revealing;
        private Process runtime;
        private bool runtimeHelp;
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
            byte[] hash;
            using (var sha = SHA256.Create())
                hash = sha.ComputeHash(Encoding.UTF8.GetBytes(state.ToUpperInvariant()));
            RunDesktop(state, args, "AxisEvo-" + BitConverter.ToString(hash));
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void RunDesktop(string state, string[] args, string instanceName)
        {
            using (var singleton = new Mutex(false, @"Local\" + instanceName))
            {
                bool owns;
                try { owns = singleton.WaitOne(0); }
                catch (AbandonedMutexException) { owns = true; }
                if (!owns)
                {
                    SingleInstance.Activate(instanceName);
                    return;
                }
                using (var launcher = new Launcher(state, args))
                {
                    try
                    {
                        CleanOldHandoffs(state);
                        using (var pipe = new SingleInstance(instanceName, () => launcher.OnUi(launcher.ActivateWindow)))
                            Application.Run(launcher);
                    }
                    finally { singleton.ReleaseMutex(); }
                    launcher.InstallDownloadedUpdate();
                }
            }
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
            browserFallback = Array.IndexOf(args, "--browser-fallback") >= 0;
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
            MinimumSize = new Size(440, 360);
            Size = new Size(1280, 820);
            windowState = new DesktopWindowState(state);
            if (!windowState.Bounds.IsEmpty)
            {
                StartPosition = FormStartPosition.Manual;
                Bounds = windowState.Bounds;
            }
            if (windowState.Maximized) WindowState = FormWindowState.Maximized;
            HandleCreated += delegate { windowState.ApplyTitleBar(Handle); };

            splash = new SplashAssets(Icon, windowState.Dark);
            Controls.Add(splash);
            open.Text = "打开工作台";
            open.AutoSize = true;
            open.Visible = false;
            splash.Controls.Add(open);
            splash.Resize += delegate { PositionOpenButton(); };
            open.Click += delegate { OpenWorkbench(); };

            var menu = new ContextMenuStrip();
            menu.Items.Add("打开工作台", null, (sender, evt) => ActivateWindow());
            AddTrayOption(menu, "最小化时收进托盘", windowState.MinimizeToTray,
                value => windowState.MinimizeToTray = value);
            AddTrayOption(menu, "关闭窗口时收进托盘", windowState.CloseToTray,
                value => windowState.CloseToTray = value);
            menu.Items.Add("退出 Axis-Evo", null, (sender, evt) => { quitting = true; Close(); });
            tray = new NotifyIcon { Icon = Icon, Text = "Axis-Evo", ContextMenuStrip = menu, Visible = true };
            tray.DoubleClick += delegate { ActivateWindow(); };
            Resize += delegate
            {
                if (WindowState == FormWindowState.Minimized && windowState.MinimizeToTray) Hide();
                else if (WindowState != FormWindowState.Minimized &&
                    windowState.Maximized != (WindowState == FormWindowState.Maximized)) SaveWindowState();
            };
            ResizeEnd += delegate { SaveWindowState(); };

            startup.Interval = 45000;
            startup.Tick += delegate
            {
                startup.Stop();
                ShowNotice("启动超时。请查看当前用户 Axis-Evo/Preview 下的 startup.log。");
                StopRuntime();
            };
            Shown += delegate
            {
                splash.Update();
                BeginInvoke((Action)StartRuntime);
            };
            FormClosing += (sender, evt) =>
            {
                SaveWindowState();
                if (!quitting && evt.CloseReason == CloseReason.UserClosing && windowState.CloseToTray)
                {
                    evt.Cancel = true;
                    if (host != null) host.LockThesis();
                    Hide();
                    return;
                }
                startup.Stop();
                if (host != null) host.Dispose();
                StopRuntime();
                tray.Visible = false;
                tray.Dispose();
                menu.Dispose();
            };
        }

        private void AddTrayOption(ContextMenuStrip menu, string label, bool enabled, Action<bool> change)
        {
            var item = new ToolStripMenuItem(label) { Checked = enabled, CheckOnClick = true };
            item.CheckedChanged += delegate { change(item.Checked); SaveWindowState(); };
            menu.Items.Add(item);
        }

        private void SaveWindowState()
        {
            if (WindowState != FormWindowState.Minimized)
            {
                windowState.Maximized = WindowState == FormWindowState.Maximized;
                windowState.Bounds = windowState.Maximized ? RestoreBounds : Bounds;
            }
            windowState.Save();
        }

        private void ActivateWindow()
        {
            Show();
            if (WindowState == FormWindowState.Minimized)
                WindowState = windowState.Maximized ? FormWindowState.Maximized : FormWindowState.Normal;
            TopMost = true;
            Activate();
            TopMost = false;
        }

        private void PositionOpenButton()
        {
            open.Location = new Point((splash.Width - open.Width) / 2,
                Math.Min(splash.Height - 44, Math.Max(36, splash.Height / 2 - 126) + 249));
        }

        private void ShowNotice(string message)
        {
            revealing = false;
            splash.Notice = message;
            splash.Show();
            splash.BringToFront();
            splash.Invalidate();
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
                        open.Hide();
                        ShowNotice("本地工作台已停止。启动失败时，请查看 startup.log。");
                        workbench = null;
                    });
                };
                runtime = child;
                if (!child.Start()) throw new InvalidOperationException("Runtime did not start");
                LogStartup(child, "AXIS_STAGE LEDGER");
                child.BeginOutputReadLine();
                child.BeginErrorReadLine();
                startup.Start();
            }
            catch (Exception error)
            {
                LogStartup(runtime, error.GetType().Name);
                StopRuntime();
                ShowNotice("无法启动本地工作台。请查看当前用户 Axis-Evo/Preview 下的 startup.log。");
            }
        }

        private void LogStartup(Process child, string line)
        {
            if (runtime != child) return;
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
            LogStartup(child, "AXIS_READY");
            workbench = match.Groups[1].Value;
            splash.Stage = 3;
            splash.Invalidate();
            if (openOnStartup) OpenWorkbench();
            else
            {
                startup.Stop();
                ShowNotice("本地工作台已就绪。");
                PositionOpenButton();
                open.Show();
            }
        }

        private void AcceptControl(Process child, string line)
        {
            if (runtime != child || child.HasExited) return;
            if (workbench == null && (line == "AXIS_STAGE MEMORY" || line == "AXIS_STAGE RUNTIME"))
            {
                splash.Stage = line == "AXIS_STAGE MEMORY" ? 1 : 2;
                splash.Invalidate();
                LogStartup(child, line);
                return;
            }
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
                quitting = true;
                Close();
            }
            catch (IOException) { ShowNotice("更新未启动。请重新打开 Axis-Evo 后检查安装包。"); }
            catch (UnauthorizedAccessException) { ShowNotice("没有访问更新包的权限。"); }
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
                if (file.Length == 0 || file.Length > Release.MaxInstallerBytes) throw new IOException("Invalid installer size");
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

        private async void OpenWorkbench()
        {
            if (runtimeHelp)
            {
                OpenExternal(WorkbenchHost.RuntimeHelp);
                return;
            }
            if (workbench == null || host != null) return;
            open.Hide();
            try
            {
                if (!WorkbenchHost.RuntimeAvailable())
                {
                    startup.Stop();
                    ShowNotice(browserFallback ? "缺少 WebView2 Runtime。已使用系统浏览器打开工作台。"
                        : "此系统缺少 Microsoft Edge WebView2 Evergreen Runtime。安装后请重启 Axis-Evo。");
                    if (browserFallback) OpenExternal(workbench);
                    else
                    {
                        runtimeHelp = true;
                        open.Text = "获取 WebView2 Runtime";
                        PositionOpenButton();
                        open.Show();
                    }
                    return;
                }
                splash.Notice = null;
                splash.Invalidate();
                startup.Start();
                host = new WorkbenchHost(workbench, windowState.Dark ? Color.FromArgb(22, 24, 29) : Color.FromArgb(247, 241, 230));
                Controls.Add(host.View);
                splash.BringToFront();
                await host.Open(statePath, windowState, OpenExternal, ApplyTheme, frame =>
                {
                    splash.ShowCanvasFrame(frame);
                    LogStartup(runtime, "AXIS_SPLASH_CANVAS");
                }, RevealWorkbench, WorkbenchFailed);
            }
            catch (Exception error) when (error is InvalidOperationException || error is IOException ||
                error is UnauthorizedAccessException || error is System.Runtime.InteropServices.COMException)
            {
                LogStartup(runtime, error.GetType().Name);
                WorkbenchFailed("无法初始化 WebView2。请重新打开 Axis-Evo。");
            }
        }

        private void OpenExternal(string address)
        {
            try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); }
            catch (System.ComponentModel.Win32Exception) { WorkbenchFailed("无法启动系统浏览器。"); }
        }

        private void ApplyTheme(bool dark, string themeMode, string uiStyle)
        {
            windowState.Dark = splash.Dark = dark;
            windowState.ThemeMode = themeMode;
            windowState.UiStyle = uiStyle;
            windowState.ApplyTitleBar(Handle);
            windowState.Save();
            splash.Invalidate();
        }

        private void RevealWorkbench(Bitmap frame)
        {
            if (IsDisposed || Disposing || runtime == null)
            {
                if (frame != null) frame.Dispose();
                return;
            }
            startup.Stop();
            revealing = true;
            LogStartup(runtime, "AXIS_FRAME_READY");
            splash.Reveal(frame, () =>
            {
                if (!revealing) return;
                splash.Hide();
                host.View.BringToFront();
                host.View.Focus();
            });
        }

        private void WorkbenchFailed(string message)
        {
            if (IsDisposed || Disposing) return;
            startup.Stop();
            ShowNotice(message);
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
