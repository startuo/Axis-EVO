using System;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Win32;

namespace AxisEvo.Desktop
{
    internal sealed class DesktopWindowState
    {
        private readonly string path;
        internal Rectangle Bounds;
        internal bool Maximized;
        internal bool CloseToTray;
        internal bool MinimizeToTray = true;
        internal bool Dark;
        internal string ThemeMode = "light";
        internal string UiStyle = "default";

        internal DesktopWindowState(string profile)
        {
            path = Path.Combine(profile, "desktop-window.txt");
            try
            {
                var values = File.ReadAllText(path).Split(',');
                int x, y, width, height;
                if ((values.Length != 8 && values.Length != 10) || !int.TryParse(values[0], out x) || !int.TryParse(values[1], out y)
                    || !int.TryParse(values[2], out width) || !int.TryParse(values[3], out height)) return;
                var saved = new Rectangle(x, y, width, height);
                if (width >= 440 && height >= 360 && Screen.AllScreens.Any(screen =>
                    Rectangle.Intersect(screen.WorkingArea, saved).Width >= 160 &&
                    Rectangle.Intersect(screen.WorkingArea, saved).Height >= 100))
                    Bounds = saved;
                Maximized = values[4] == "1";
                CloseToTray = values[5] == "1";
                MinimizeToTray = values[6] == "1";
                Dark = values[7] == "1";
                ThemeMode = Dark ? "dark" : "light";
                if (values.Length == 10 && IsAppearance(values[8], values[9]))
                {
                    ThemeMode = values[8];
                    UiStyle = values[9];
                    if (ThemeMode == "system")
                        Dark = (Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                            "AppsUseLightTheme", Dark ? 0 : 1) as int? ?? 1) == 0;
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        internal void Save()
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                string temp = path + ".tmp";
                string state = String.Join(",", new[] { Bounds.X, Bounds.Y, Bounds.Width, Bounds.Height,
                    Maximized ? 1 : 0, CloseToTray ? 1 : 0, MinimizeToTray ? 1 : 0, Dark ? 1 : 0 }
                    .Select(value => value.ToString(CultureInfo.InvariantCulture)));
                File.WriteAllText(temp, state + "," + ThemeMode + "," + UiStyle);
                if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        internal static bool IsAppearance(string mode, string style)
        {
            return (mode == "system" || mode == "light" || mode == "dark")
                && (style == "default" || style == "obsidian-prism");
        }

        internal void ApplyTitleBar(IntPtr window)
        {
            int darkValue = Dark ? 1 : 0;
            int rounded = 2;
            int mica = 2;
            DwmSetWindowAttribute(window, 20, ref darkValue, sizeof(int));
            DwmSetWindowAttribute(window, 33, ref rounded, sizeof(int));
            DwmSetWindowAttribute(window, 38, ref mica, sizeof(int));
        }

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);
    }
}
