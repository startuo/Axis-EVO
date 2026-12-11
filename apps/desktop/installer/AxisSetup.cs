using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using AxisEvo.Installation;
using Microsoft.Win32;

namespace AxisEvo.Installer
{
    internal static class Program
    {
        internal const string ProductName = "Axis-Evo";
        internal static readonly string ProductVersion = ResolveProductVersion();
        internal const string Publisher = "Axis-Evo";
        internal const string UninstallSubKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\AxisEvo";
        internal const string TrailerMagic = "AXSFX002";

        private static string ResolveProductVersion()
        {
            var version = Assembly.GetExecutingAssembly().GetCustomAttribute<AssemblyInformationalVersionAttribute>();
            if (version == null)
                throw new InvalidOperationException("安装程序缺少发布版本。");
            return version.InformationalVersion;
        }

        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [STAThread]
        private static int Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }

            bool silent = false;
            bool uninstall = false;
            bool noShortcuts = false;
            bool noLaunch = false;
            string customDir = null;
            string previewPath = null;

            foreach (string raw in args)
            {
                if (raw.Equals("--silent", StringComparison.OrdinalIgnoreCase)) silent = true;
                else if (raw.Equals("--uninstall", StringComparison.OrdinalIgnoreCase)) uninstall = true;
                else if (raw.Equals("--no-shortcuts", StringComparison.OrdinalIgnoreCase)) noShortcuts = true;
                else if (raw.Equals("--no-launch", StringComparison.OrdinalIgnoreCase)) noLaunch = true;
                else if (raw.StartsWith("--dir=", StringComparison.OrdinalIgnoreCase)) customDir = raw.Substring(6).Trim('"');
                else if (raw.StartsWith("--preview-screenshot=", StringComparison.OrdinalIgnoreCase)) previewPath = raw.Substring(21).Trim('"');
            }

            string defaultDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Axis-Evo"
            );
            string installDir = String.IsNullOrWhiteSpace(customDir) ? defaultDir : Path.GetFullPath(customDir);

            if (uninstall)
            {
                return RunUninstall(installDir, silent, noShortcuts);
            }

            if (!String.IsNullOrEmpty(previewPath))
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (var form = new SetupForm(installDir, noShortcuts, noLaunch))
                {
                    form.ShowInTaskbar = false;
                    form.Show();
                    form.Refresh();
                    Application.DoEvents();
                    using (var bmp = new Bitmap(form.Width, form.Height))
                    {
                        form.DrawToBitmap(bmp, new Rectangle(0, 0, form.Width, form.Height));
                        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(previewPath)));
                        bmp.Save(previewPath, System.Drawing.Imaging.ImageFormat.Png);
                    }
                    form.Hide();
                }
                return 0;
            }

            if (silent)
            {
                try
                {
                    InstallerEngine.Install(installDir, !noShortcuts, !noShortcuts, null);
                    if (!noLaunch)
                    {
                        InstallerEngine.LaunchApp(installDir);
                    }
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine("Axis-Evo silent install failed: " + ex.Message);
                    return 1;
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var form = new SetupForm(installDir, noShortcuts, noLaunch))
            {
                Application.Run(form);
                return form.ExitCode;
            }
        }

        private static int RunUninstall(string installDir, bool silent, bool skipRegistry)
        {
            if (!silent)
            {
                var confirm = MessageBox.Show(
                    "确定要卸载 Axis-Evo 吗？\n\n您的本地工作区设置与数据将保留在用户配置目录中。",
                    "卸载 Axis-Evo",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question
                );
                if (confirm != DialogResult.Yes) return 0;
            }

            try
            {
                string root = InstallOwnership.Root(installDir);
                using (new InstallLock())
                {
                    var owned = InstallOwnership.Read(root);
                    if (owned == null)
                        throw new InvalidDataException("缺少安装文件清单，请先用新版安装包原位修复。");
                    InstallerEngine.StopRunningProcesses(root);
                    InstallOwnership.Retire(root, owned, null);
                    if (!skipRegistry) InstallerEngine.RemoveSystemEntries(root);
                    InstallerEngine.RemoveUninstaller(root);
                }
                if (!silent)
                {
                    MessageBox.Show("Axis-Evo 已完成卸载。", "卸载 Axis-Evo", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                return 0;
            }
            catch (Exception ex)
            {
                if (!silent)
                {
                    MessageBox.Show("卸载失败：" + ex.Message, "卸载 Axis-Evo", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                else
                {
                    Console.Error.WriteLine("Uninstall failed: " + ex.Message);
                }
                return 1;
            }
        }
    }

    internal static class InstallerEngine
    {
        internal static void StopRunningProcesses(string installDir)
        {
            var executables = new HashSet<string>(InstallOwnership.Names)
            {
                Path.Combine(installDir, "Axis-Evo.exe"),
                Path.Combine(installDir, @"resources\runtime\python.exe"),
                Path.Combine(installDir, @"resources\runtime\pythonw.exe"),
            };
            bool stoppedAny = false;
            foreach (string procName in new[] { "Axis-Evo", "python", "pythonw" })
            {
                try
                {
                    foreach (var p in Process.GetProcessesByName(procName))
                    {
                        try
                        {
                            string path = p.MainModule != null ? p.MainModule.FileName : null;
                            if (executables.Contains(path))
                            {
                                p.Kill();
                                p.WaitForExit(4000);
                                stoppedAny = true;
                            }
                        }
                        catch { }
                        finally { p.Dispose(); }
                    }
                }
                catch { }
            }
            if (stoppedAny) Thread.Sleep(280);
        }

        private static Dictionary<string, ZipArchiveEntry> CheckArchive(ZipArchive archive, string root)
        {
            var entries = new Dictionary<string, ZipArchiveEntry>(InstallOwnership.Names);
            var paths = new HashSet<string>(InstallOwnership.Names);
            foreach (var entry in archive.Entries)
            {
                string name = entry.FullName.Replace('\\', '/');
                string path = InstallOwnership.Resolve(root, name);
                if (!paths.Add(path)) throw new InvalidDataException("安装包包含重复文件路径。");
                InstallPaths.Exists(path, true);
                entries.Add(name, entry);
            }
            if (!entries.ContainsKey("Axis-Evo.exe")) throw new InvalidDataException("安装包缺少桌面程序。");
            foreach (string path in paths)
                for (string parent = Path.GetDirectoryName(path); !InstallOwnership.Names.Equals(parent, root); parent = Path.GetDirectoryName(parent))
                    if (paths.Contains(parent)) throw new InvalidDataException("安装文件与父目录冲突。");
            return entries;
        }

        private static byte[] ExtractEntryWithRetry(ZipArchiveEntry entry, string destPath)
        {
            int[] delaysMs = { 120, 240, 480, 800, 1200 };
            string temporary = Path.Combine(Path.GetDirectoryName(destPath), ".axis-file-" + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                byte[] digest;
                using (var input = entry.Open())
                using (var output = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write))
                using (var sha = SHA256.Create())
                using (var hashed = new CryptoStream(output, sha, CryptoStreamMode.Write, true))
                {
                    input.CopyTo(hashed);
                    hashed.FlushFinalBlock();
                    digest = sha.Hash;
                }
                File.SetLastWriteTime(temporary, entry.LastWriteTime.LocalDateTime);
                ReplaceWithRetry(temporary, destPath, delaysMs);
                return digest;
            }
            finally { File.Delete(temporary); }
        }

        private static void ReplaceWithRetry(string temporary, string destPath, int[] delaysMs)
        {
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    InstallOwnership.Replace(temporary, destPath);
                    return;
                }
                catch (IOException)
                {
                    if (attempt >= delaysMs.Length) throw;
                    Thread.Sleep(delaysMs[attempt]);
                }
                catch (UnauthorizedAccessException)
                {
                    if (attempt >= delaysMs.Length) throw;
                    Thread.Sleep(delaysMs[attempt]);
                }
            }
        }

        internal static void Install(
            string installDir,
            bool createDesktopShortcut,
            bool registerSystemEntries,
            Action<int, string> onProgress)
        {
            string root = InstallOwnership.Root(installDir);
            using (new InstallLock())
                Install(root, InstallOwnership.Read(root), createDesktopShortcut, registerSystemEntries, onProgress);
        }

        private static void Install(string targetRoot, Dictionary<string, byte[]> previous, bool createDesktopShortcut,
            bool registerSystemEntries, Action<int, string> onProgress)
        {
            string selfExe = Path.GetFullPath(Application.ExecutablePath);

            Action<int, string> report = (pct, msg) =>
            {
                if (onProgress != null) onProgress(pct, msg);
            };

            report(6, "正在校验安装包完整性...");
            SfxTrailer payload;
            using (var source = File.OpenRead(selfExe))
                payload = SfxTrailer.Read(source, Program.TrailerMagic);
            if (payload == null) throw new InvalidDataException("安装包结构不完整（缺少载荷尾标）。");
            var installed = new Dictionary<string, byte[]>(InstallOwnership.Names);

            // 1. 独立验证载荷 SHA-256 并写入临时 ZIP 流供解压
            string tempZip = Path.Combine(Path.GetTempPath(), "axis-evo-payload-" + Guid.NewGuid().ToString("N") + ".zip");
            try
            {
                using (var src = new FileStream(selfExe, FileMode.Open, FileAccess.Read, FileShare.Read))
                using (var dst = new FileStream(tempZip, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                using (var sha = SHA256.Create())
                {
                    src.Seek(payload.Offset, SeekOrigin.Begin);
                    byte[] buffer = new byte[128 * 1024];
                    long remaining = payload.Length;
                    while (remaining > 0)
                    {
                        int chunk = src.Read(buffer, 0, (int)Math.Min(buffer.Length, remaining));
                        if (chunk <= 0) throw new EndOfStreamException("读取安装包载荷提前结束。");
                        sha.TransformBlock(buffer, 0, chunk, null, 0);
                        dst.Write(buffer, 0, chunk);
                        remaining -= chunk;
                        int pct = 6 + (int)(((payload.Length - remaining) * 18L) / payload.Length);
                        report(pct, "正在校验安装包 SHA-256...");
                    }
                    sha.TransformFinalBlock(new byte[0], 0, 0);
                    if (!BytesEqual(sha.Hash, payload.Sha256))
                        throw new InvalidDataException("安装包 SHA-256 完整性校验失败，请重新下载。");
                }

                using (var archive = ZipFile.OpenRead(tempZip))
                {
                    var entries = CheckArchive(archive, targetRoot);
                    report(26, "正在准备安装目录...");
                    StopRunningProcesses(targetRoot);
                    Directory.CreateDirectory(targetRoot);
                    int total = entries.Count;
                    int done = 0;
                    foreach (var entry in entries)
                    {
                        done++;
                        string destPath = InstallOwnership.Resolve(targetRoot, entry.Key);
                        InstallPaths.Exists(destPath, true);
                        Directory.CreateDirectory(Path.GetDirectoryName(destPath));
                        installed.Add(entry.Key, ExtractEntryWithRetry(entry.Value, destPath));

                        if (done % 18 == 0 || done == total)
                        {
                            int pct = 26 + (int)((done * 62L) / total);
                            report(pct, String.Format("正在安装 Axis-Evo ({0}/{1})...", done, total));
                        }
                    }
                }
            }
            finally
            {
                try { if (File.Exists(tempZip)) File.Delete(tempZip); } catch { }
            }

            report(90, "正在生成卸载程序与系统快捷方式...");
            InstallOwnership.Retire(targetRoot, previous, installed);
            InstallOwnership.Publish(targetRoot, selfExe, payload.Offset, installed);
            string uninstallerPath = Path.Combine(targetRoot, InstallOwnership.Uninstaller);

            string mainExe = Path.Combine(targetRoot, "Axis-Evo.exe");
            string iconPath = Path.Combine(targetRoot, "resources", "axis.ico");
            if (!File.Exists(iconPath)) iconPath = mainExe;

            if (registerSystemEntries)
            {
                string startDir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.Programs),
                    Program.ProductName
                );
                Directory.CreateDirectory(startDir);
                CreateShortcut(Path.Combine(startDir, "Axis-Evo.lnk"), mainExe, targetRoot, iconPath, "Axis-Evo Local Agent Workbench");

                if (createDesktopShortcut)
                {
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    CreateShortcut(Path.Combine(desktop, "Axis-Evo.lnk"), mainExe, targetRoot, iconPath, "Axis-Evo Local Agent Workbench");
                }

                RegisterUninstall(targetRoot, uninstallerPath, iconPath);
            }

            report(100, "安装完成，随时可以开始使用 Axis-Evo");
        }

        internal static void LaunchApp(string installDir)
        {
            string mainExe = Path.Combine(Path.GetFullPath(installDir), "Axis-Evo.exe");
            if (File.Exists(mainExe))
            {
                Process.Start(new ProcessStartInfo(mainExe)
                {
                    WorkingDirectory = Path.GetFullPath(installDir),
                    UseShellExecute = true,
                });
            }
        }

        internal static void RemoveUninstaller(string installDir)
        {
            string installed = Path.Combine(installDir, InstallOwnership.Uninstaller);
            if (!InstallPaths.Exists(installed, true)) return;
            if (!InstallOwnership.Names.Equals(Path.GetFullPath(Application.ExecutablePath), installed))
            {
                File.Delete(installed);
                return;
            }

            // The cleanup helper waits while the running image is still mapped, including during the success dialog.
            string leaf = ".axis-uninstalled-" + Guid.NewGuid().ToString("N") + ".exe";
            string renamed = Path.Combine(installDir, leaf);
            File.Move(installed, renamed);
            try
            {
                string installerPid;
                using (Process current = Process.GetCurrentProcess())
                    installerPid = current.Id.ToString(CultureInfo.InvariantCulture);
                string command = "Wait-Process -Id " + installerPid + " -ErrorAction SilentlyContinue; " +
                    "[IO.File]::Delete([IO.Path]::Combine([Environment]::CurrentDirectory, '" + leaf + "'))";
                string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
                var start = new ProcessStartInfo(powershell, "-NoLogo -NoProfile -NonInteractive -Command \"" + command + "\"")
                {
                    WorkingDirectory = installDir,
                    CreateNoWindow = true,
                    UseShellExecute = false,
                    WindowStyle = ProcessWindowStyle.Hidden,
                };
                using (Process cleanup = Process.Start(start))
                    if (cleanup == null) throw new IOException("无法清理已退出的卸载程序。");
            }
            catch
            {
                File.Move(renamed, installed);
                throw;
            }
        }

        internal static void RemoveSystemEntries(string installDir)
        {
            string executable = Path.Combine(installDir, "Axis-Evo.exe");
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            foreach (string path in new[] { Path.Combine(desktop, "Axis-Evo.lnk"), Path.Combine(programs, Program.ProductName, "Axis-Evo.lnk") })
                if (File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0)
                    WithShortcut(path, shortcut =>
                    {
                        if (InstallOwnership.Names.Equals((string)shortcut.TargetPath, executable)) File.Delete(path);
                    });

            using (var key = Registry.CurrentUser.OpenSubKey(Program.UninstallSubKey))
                if (key == null || !InstallOwnership.Names.Equals(key.GetValue("InstallLocation") as string, installDir)) return;
            Registry.CurrentUser.DeleteSubKeyTree(Program.UninstallSubKey, false);
        }

        private static void WithShortcut(string path, Action<dynamic> action)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return;
                dynamic shell = Activator.CreateInstance(shellType);
                try
                {
                    dynamic shortcut = shell.CreateShortcut(path);
                    try { action(shortcut); }
                    finally { Marshal.ReleaseComObject(shortcut); }
                }
                finally
                {
                    try { Marshal.ReleaseComObject(shell); } catch { }
                }
            }
            catch { }
        }

        private static void CreateShortcut(string shortcutPath, string targetPath, string workDir, string iconPath, string description)
        {
            WithShortcut(shortcutPath, shortcut =>
            {
                shortcut.TargetPath = targetPath;
                shortcut.WorkingDirectory = workDir;
                shortcut.Description = description;
                shortcut.IconLocation = iconPath + ",0";
                shortcut.Save();
            });
        }

        private static void RegisterUninstall(string installDir, string uninstallerPath, string iconPath)
        {
            using (var key = Registry.CurrentUser.CreateSubKey(Program.UninstallSubKey))
            {
                if (key == null) return;
                key.SetValue("DisplayName", Program.ProductName);
                key.SetValue("DisplayVersion", Program.ProductVersion);
                key.SetValue("Publisher", Program.Publisher);
                key.SetValue("InstallLocation", installDir);
                key.SetValue("DisplayIcon", iconPath);
                key.SetValue("UninstallString", "\"" + uninstallerPath + "\" --uninstall --dir=\"" + installDir + "\"");
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        private static bool BytesEqual(byte[] a, byte[] b)
        {
            if (a == null || b == null || a.Length != b.Length) return false;
            int diff = 0;
            for (int i = 0; i < a.Length; i++) diff |= a[i] ^ b[i];
            return diff == 0;
        }
    }

    internal sealed class SetupForm : Form
    {
        private static readonly Color StatusTextColor = Color.FromArgb(165, 161, 152);
        private readonly float dpiScale;
        private readonly bool skipSystemEntries;
        private readonly bool skipLaunch;
        private readonly Image brandEmblem;
        private readonly Image brandWordmark;
        private readonly TextBox dirBox;
        private readonly Button browseBtn;
        private readonly CheckBox desktopChk;
        private readonly CheckBox launchChk;
        private readonly Button actionBtn;
        private readonly Button minBtn;
        private readonly Button closeBtn;
        private readonly Label statusLabel;
        private readonly Label percentLabel;
        private int progressValue;
        private bool installing;
        private bool installed;
        private Point dragOrigin;
        private bool dragging;

        internal int ExitCode { get; private set; }

        [DllImport("Gdi32.dll", EntryPoint = "CreateRoundRectRgn")]
        private static extern IntPtr CreateRoundRectRgn(int left, int top, int right, int bottom, int wEllipse, int hEllipse);

        [DllImport("dwmapi.dll", PreserveSig = true)]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int dwAttribute, ref int pvAttribute, int cbAttribute);

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyModernCorners();
        }

        private void ApplyModernCorners()
        {
            try
            {
                int preference = 2; // DWMWCP_ROUND（Windows 11 原生抗锯齿圆角与阴影）
                int hr = DwmSetWindowAttribute(Handle, 33, ref preference, Marshal.SizeOf(typeof(int)));
                if (hr == 0) return;
            }
            catch { }
            Region = Region.FromHrgn(CreateRoundRectRgn(0, 0, Width + 1, Height + 1, S(20), S(20)));
        }

        private int S(float logicalPx) { return (int)Math.Round(logicalPx * dpiScale); }

        private Font UiFont(float logicalPx, FontStyle style = FontStyle.Regular, string family = "Microsoft YaHei UI")
        {
            return new Font(family, logicalPx * dpiScale, style, GraphicsUnit.Pixel);
        }

        internal SetupForm(string initialDir, bool noShortcuts, bool noLaunch)
        {
            using (var g = CreateGraphics())
            {
                dpiScale = Math.Max(1.0f, g.DpiX / 96.0f);
            }
            skipSystemEntries = noShortcuts;
            skipLaunch = noLaunch;

            brandEmblem = LoadEmbeddedImage("axis-mark-light.png");
            brandWordmark = LoadEmbeddedImage("axis-wordmark.png");

            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleMode = AutoScaleMode.None;
            ClientSize = new Size(S(580), S(396));
            BackColor = Color.FromArgb(18, 18, 16);
            ForeColor = Color.FromArgb(244, 243, 239);
            Font = UiFont(13f);
            DoubleBuffered = true;
            Text = "Axis-Evo 安装程序";
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            minBtn = new Button
            {
                Text = "−",
                Font = UiFont(16f, FontStyle.Regular, "Segoe UI"),
                Size = new Size(S(34), S(30)),
                Location = new Point(Width - S(82), S(12)),
                FlatStyle = FlatStyle.Flat,
                ForeColor = Color.FromArgb(185, 182, 174),
                BackColor = Color.FromArgb(26, 25, 22),
                Cursor = Cursors.Hand,
                TabStop = false,
            };
            minBtn.FlatAppearance.BorderSize = 0;
            minBtn.FlatAppearance.MouseOverBackColor = Color.FromArgb(46, 44, 40);
            minBtn.Click += (s, e) => { WindowState = FormWindowState.Minimized; };
            Controls.Add(minBtn);

            closeBtn = new Button
            {
                Text = "×",
                Font = UiFont(18f, FontStyle.Regular, "Segoe UI"),
                Size = new Size(S(34), S(30)),
                Location = new Point(Width - S(44), S(12)),
                FlatStyle = FlatStyle.Flat,
                ForeColor = Color.FromArgb(185, 182, 174),
                BackColor = Color.FromArgb(26, 25, 22),
                Cursor = Cursors.Hand,
                TabStop = false,
            };
            closeBtn.FlatAppearance.BorderSize = 0;
            closeBtn.FlatAppearance.MouseOverBackColor = Color.FromArgb(148, 52, 48);
            closeBtn.Click += (s, e) => { if (!installing) Close(); };
            Controls.Add(closeBtn);

            var dirLabel = new Label
            {
                Text = "安装目录",
                Location = new Point(S(46), S(168)),
                AutoSize = true,
                ForeColor = Color.FromArgb(185, 182, 174),
                BackColor = Color.FromArgb(22, 22, 20),
                Font = UiFont(12f),
            };
            Controls.Add(dirLabel);

            dirBox = new TextBox
            {
                Text = initialDir,
                Location = new Point(S(46), S(192)),
                Size = new Size(S(392), S(28)),
                BackColor = Color.FromArgb(28, 27, 24),
                ForeColor = Color.FromArgb(244, 243, 239),
                BorderStyle = BorderStyle.FixedSingle,
                Font = UiFont(12.5f, FontStyle.Regular, "Consolas"),
            };
            Controls.Add(dirBox);

            browseBtn = new Button
            {
                Text = "更改目录",
                Location = new Point(S(448), S(190)),
                Size = new Size(S(86), S(29)),
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(34, 33, 30),
                ForeColor = Color.FromArgb(244, 243, 239),
                Cursor = Cursors.Hand,
                Font = UiFont(12f),
            };
            browseBtn.FlatAppearance.BorderColor = Color.FromArgb(62, 60, 54);
            browseBtn.FlatAppearance.BorderSize = 1;
            browseBtn.FlatAppearance.MouseOverBackColor = Color.FromArgb(48, 46, 42);
            browseBtn.Click += (s, e) => ChooseDirectory();
            Controls.Add(browseBtn);

            desktopChk = new CheckBox
            {
                Text = "创建桌面快捷方式",
                Checked = !noShortcuts,
                Enabled = !noShortcuts,
                Location = new Point(S(46), S(234)),
                AutoSize = true,
                ForeColor = Color.FromArgb(215, 212, 204),
                BackColor = Color.FromArgb(22, 22, 20),
                Font = UiFont(12.5f),
            };
            Controls.Add(desktopChk);

            launchChk = new CheckBox
            {
                Text = "安装完成后立即启动 Axis-Evo",
                Checked = !noLaunch,
                Location = new Point(S(216), S(234)),
                AutoSize = true,
                ForeColor = Color.FromArgb(215, 212, 204),
                BackColor = Color.FromArgb(22, 22, 20),
                Font = UiFont(12.5f),
            };
            Controls.Add(launchChk);

            statusLabel = new Label
            {
                Text = "准备就绪，将安装独立桌面程序与本地运行环境",
                Location = new Point(S(44), S(284)),
                Size = new Size(S(410), S(22)),
                ForeColor = StatusTextColor,
                BackColor = Color.FromArgb(18, 18, 16),
                Font = UiFont(12f),
            };
            Controls.Add(statusLabel);

            percentLabel = new Label
            {
                Text = "0%",
                Location = new Point(S(468), S(284)),
                Size = new Size(S(68), S(22)),
                TextAlign = ContentAlignment.TopRight,
                ForeColor = Color.FromArgb(212, 137, 106),
                BackColor = Color.FromArgb(18, 18, 16),
                Font = UiFont(12.5f, FontStyle.Bold, "Consolas"),
            };
            Controls.Add(percentLabel);

            actionBtn = new Button
            {
                Text = "立即安装",
                Location = new Point(S(404), S(332)),
                Size = new Size(S(132), S(38)),
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(244, 243, 239),
                ForeColor = Color.FromArgb(17, 17, 16),
                Cursor = Cursors.Hand,
                Font = UiFont(13.5f, FontStyle.Bold),
            };
            actionBtn.FlatAppearance.BorderSize = 0;
            actionBtn.FlatAppearance.MouseOverBackColor = Color.FromArgb(255, 255, 255);
            actionBtn.Click += (s, e) => OnActionClick();
            Controls.Add(actionBtn);

            MouseDown += (s, e) => { if (e.Button == MouseButtons.Left) { dragging = true; dragOrigin = e.Location; } };
            MouseMove += (s, e) => { if (dragging) Location = new Point(Left + e.X - dragOrigin.X, Top + e.Y - dragOrigin.Y); };
            MouseUp += (s, e) => { dragging = false; };
        }

        private static Image LoadEmbeddedImage(string name)
        {
            var asm = Assembly.GetExecutingAssembly();
            using (var stream = asm.GetManifestResourceStream(name))
            {
                if (stream == null) return null;
                using (var temp = Image.FromStream(stream))
                {
                    return new Bitmap(temp);
                }
            }
        }

        private void ChooseDirectory()
        {
            using (var dlg = new FolderBrowserDialog { Description = "选择 Axis-Evo 安装目录", SelectedPath = dirBox.Text })
            {
                if (dlg.ShowDialog(this) == DialogResult.OK && !String.IsNullOrWhiteSpace(dlg.SelectedPath))
                {
                    string selected = dlg.SelectedPath;
                    if (!Path.GetFileName(selected.TrimEnd('\\')).Equals("Axis-Evo", StringComparison.OrdinalIgnoreCase))
                    {
                        selected = Path.Combine(selected, "Axis-Evo");
                    }
                    dirBox.Text = selected;
                }
            }
        }

        private void OnActionClick()
        {
            if (installing) return;
            if (installed)
            {
                if (launchChk.Checked && !skipLaunch)
                {
                    InstallerEngine.LaunchApp(dirBox.Text.Trim());
                }
                Close();
                return;
            }

            string target = dirBox.Text.Trim();
            if (String.IsNullOrWhiteSpace(target) || !Path.IsPathRooted(target))
            {
                MessageBox.Show(this, "请选择有效的本地安装目录。", "Axis-Evo 安装程序", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            installing = true;
            dirBox.Enabled = false;
            browseBtn.Enabled = false;
            desktopChk.Enabled = false;
            actionBtn.Enabled = false;
            closeBtn.Enabled = false;
            actionBtn.Text = "正在安装...";
            statusLabel.ForeColor = StatusTextColor;

            bool makeDesktop = desktopChk.Checked && !skipSystemEntries;
            bool regSystem = !skipSystemEntries;

            Task.Run(() =>
            {
                try
                {
                    InstallerEngine.Install(target, makeDesktop, regSystem, (pct, text) =>
                    {
                        BeginInvoke((Action)(() =>
                        {
                            progressValue = Math.Max(0, Math.Min(100, pct));
                            statusLabel.Text = text;
                            percentLabel.Text = progressValue + "%";
                            Invalidate(new Rectangle(S(44), S(306), S(492), S(16)));
                        }));
                    });
                    BeginInvoke((Action)(() =>
                    {
                        installing = false;
                        installed = true;
                        ExitCode = 0;
                        closeBtn.Enabled = true;
                        actionBtn.Enabled = true;
                        actionBtn.Text = launchChk.Checked && !skipLaunch ? "启动 Axis-Evo" : "完成";
                    }));
                }
                catch (Exception ex)
                {
                    BeginInvoke((Action)(() =>
                    {
                        installing = false;
                        ExitCode = 1;
                        dirBox.Enabled = true;
                        browseBtn.Enabled = true;
                        desktopChk.Enabled = !skipSystemEntries;
                        closeBtn.Enabled = true;
                        actionBtn.Enabled = true;
                        actionBtn.Text = "重试安装";
                        statusLabel.ForeColor = Color.FromArgb(224, 98, 89);
                        statusLabel.Text = "安装失败：" + ex.Message;
                    }));
                }
            });
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;

            // 1. 暖黑曜渐变背景
            using (var bg = new LinearGradientBrush(ClientRectangle, Color.FromArgb(29, 28, 25), Color.FromArgb(14, 14, 13), 135f))
            {
                g.FillRectangle(bg, ClientRectangle);
            }

            // 2. 细腻暗金轨道线（与启动页一脉相承）
            using (var pen1 = new Pen(Color.FromArgb(30, 212, 137, 106), 1f))
            using (var pen2 = new Pen(Color.FromArgb(18, 212, 137, 106), 1f))
            {
                g.DrawEllipse(pen1, S(60), S(-34), S(460), S(220));
                g.DrawEllipse(pen2, S(12), S(-62), S(556), S(276));
            }

            // 3. 外框细描边
            using (var border = new Pen(Color.FromArgb(36, 255, 252, 245), 1f))
            {
                g.DrawRectangle(border, 0, 0, Width - 1, Height - 1);
            }

            // 4. 顶部版本徽标
            using (var badgeFont = UiFont(11.5f, FontStyle.Regular, "Consolas"))
            using (var badgeBrush = new SolidBrush(Color.FromArgb(156, 152, 143)))
            {
                g.DrawString("AXIS-EVO  " + Program.ProductVersion.ToUpperInvariant(), badgeFont, badgeBrush, S(24), S(18));
            }

            // 5. 官方 Axis 品牌组合（图形标徽 + 官方字标）
            int emblemSize = S(46);
            int wmHeight = S(30);
            int wmWidth = brandWordmark != null ? (int)(brandWordmark.Width * ((float)wmHeight / brandWordmark.Height)) : S(96);
            int gap = S(14);
            int totalW = emblemSize + gap + wmWidth;
            int startX = (Width - totalW) / 2;
            int topY = S(58);

            using (var glow = new SolidBrush(Color.FromArgb(26, 212, 137, 106)))
            {
                g.FillEllipse(glow, startX - S(10), topY - S(10), emblemSize + S(20), emblemSize + S(20));
            }
            if (brandEmblem != null)
            {
                g.DrawImage(brandEmblem, startX, topY, emblemSize, emblemSize);
            }
            if (brandWordmark != null)
            {
                g.DrawImage(brandWordmark, startX + emblemSize + gap, topY + (emblemSize - wmHeight) / 2 + S(1), wmWidth, wmHeight);
            }

            using (var subFont = UiFont(13f))
            using (var subBrush = new SolidBrush(Color.FromArgb(165, 161, 152)))
            {
                string sub = "本地可信 Agent 工作台独立安装程序";
                SizeF sz = g.MeasureString(sub, subFont);
                g.DrawString(sub, subFont, subBrush, (Width - sz.Width) / 2f, S(118));
            }

            // 6. 中部配置面板容器
            using (var panelBg = new SolidBrush(Color.FromArgb(22, 22, 20)))
            using (var panelPen = new Pen(Color.FromArgb(26, 255, 252, 245), 1f))
            {
                var panelRect = new Rectangle(S(30), S(154), Width - S(60), S(116));
                g.FillRectangle(panelBg, panelRect);
                g.DrawRectangle(panelPen, panelRect);
            }

            // 7. 进度轨道与暖金渐变进度条
            var trackRect = new Rectangle(S(44), S(310), S(492), S(6));
            using (var trackBg = new SolidBrush(Color.FromArgb(36, 255, 252, 245)))
            {
                g.FillRectangle(trackBg, trackRect);
            }
            if (progressValue > 0)
            {
                int fillW = Math.Max(S(6), (int)(trackRect.Width * (progressValue / 100.0)));
                var fillRect = new Rectangle(trackRect.X, trackRect.Y, fillW, trackRect.Height);
                using (var fillBrush = new LinearGradientBrush(trackRect, Color.FromArgb(212, 137, 106), Color.FromArgb(233, 185, 126), 0f))
                {
                    g.FillRectangle(fillBrush, fillRect);
                }
            }

            // 8. 左下角免打扰提示
            using (var footFont = UiFont(11.5f))
            using (var footBrush = new SolidBrush(Color.FromArgb(120, 116, 108)))
            {
                g.DrawString("无需管理员权限，仅安装到当前用户目录", footFont, footBrush, S(44), S(344));
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (brandEmblem != null) brandEmblem.Dispose();
                if (brandWordmark != null) brandWordmark.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
