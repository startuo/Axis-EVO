using System;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace AxisEvo.Desktop
{
    internal sealed class WorkbenchHost : IDisposable
    {
        internal const string RuntimeHelp = "https://developer.microsoft.com/microsoft-edge/webview2/";
        private readonly WebView2 view;
        private readonly Uri home;
        private bool firstFrameSeen;

        internal WorkbenchHost(string address, Color background)
        {
            home = new Uri(address);
            view = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = background };
        }

        internal static bool RuntimeAvailable()
        {
            try { return !String.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString()); }
            catch (WebView2RuntimeNotFoundException) { return false; }
        }

        internal Control View { get { return view; } }

        internal async Task Open(string profile, DesktopWindowState state, Action<string> openExternal,
            Action<bool, string, string> themeChanged,
            Action<Bitmap> splashFrame, Action<Bitmap> ready, Action<string> failed)
        {
            var environment = await CoreWebView2Environment.CreateAsync(userDataFolder: Path.Combine(profile, "webview2"));
            if (view.IsDisposed) return;
            await view.EnsureCoreWebView2Async(environment);
            if (view.IsDisposed) return;
            var core = view.CoreWebView2;
            var paintedSplash = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            bool loadingSplash = true;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.NavigationStarting += (sender, e) =>
            {
                if (IsLocal(e.Uri)) return;
                e.Cancel = true;
                if (e.IsUserInitiated && !e.IsRedirected) OpenHttps(e.Uri, openExternal);
            };
            core.FrameNavigationStarting += (sender, e) => { e.Cancel = !IsLocal(e.Uri) && !IsLocalBlob(e.Uri); };
            core.NewWindowRequested += (sender, e) =>
            {
                e.Handled = true;
                if (IsLocal(e.Uri)) core.Navigate(e.Uri);
                else if (e.IsUserInitiated) OpenHttps(e.Uri, openExternal);
            };
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            core.WebResourceRequested += (sender, e) =>
            {
                string uri = e.Request.Uri;
                if (IsLocal(uri) || IsLocalBlob(uri) || uri.StartsWith("data:", StringComparison.Ordinal)) return;
                e.Response = environment.CreateWebResourceResponse(null, 403, "Origin blocked", "");
            };
            core.ProcessFailed += (sender, e) =>
            {
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                    e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                    failed("工作台渲染进程已退出。请重新打开 Axis-Evo。");
            };
            core.NavigationCompleted += (sender, e) =>
            {
                if (loadingSplash && !e.IsSuccess) paintedSplash.TrySetResult(false);
                else if (!e.IsSuccess && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    failed("工作台页面加载失败。请重新打开 Axis-Evo。");
            };
            core.WebMessageReceived += async (sender, e) =>
            {
                if (!IsLocal(e.Source)) return;
                string message;
                try { message = e.TryGetWebMessageAsString(); }
                catch (ArgumentException) { return; }
                if (loadingSplash && message == "axis-splash-frame" && new Uri(e.Source).AbsolutePath == "/desktop-splash.html")
                {
                    paintedSplash.TrySetResult(true);
                    return;
                }
                if (message.StartsWith("axis-theme:", StringComparison.Ordinal))
                {
                    var appearance = message.Split(':');
                    if (appearance.Length == 4 && (appearance[1] == "light" || appearance[1] == "dark")
                        && DesktopWindowState.IsAppearance(appearance[2], appearance[3]))
                        themeChanged(appearance[1] == "dark", appearance[2], appearance[3]);
                }
                if (message != "axis-frame-ready" || firstFrameSeen) return;
                firstFrameSeen = true;
                Bitmap frame = await Capture(core);
                if (view.IsDisposed && frame != null) frame.Dispose();
                else if (!view.IsDisposed) ready(frame);
            };
            if (DesktopWindowState.IsAppearance(state.ThemeMode, state.UiStyle))
            {
                // A fresh loopback port starts with an empty origin-local appearance store.
                string origin = home.GetLeftPart(UriPartial.Authority);
                await core.AddScriptToExecuteOnDocumentCreatedAsync(
                    "if (self === top && location.origin === '" + origin + "') {" +
                    " const key = 'axis.appearance.v1'; if (!localStorage.getItem(key))" +
                    " localStorage.setItem(key, JSON.stringify({themeMode:'" + state.ThemeMode +
                    "',uiStyle:'" + state.UiStyle + "'})); }");
            }
            if (view.IsDisposed) return;
            core.Navigate(new Uri(home, state.Dark ? "/desktop-splash.html#dark" : "/desktop-splash.html").AbsoluteUri);
            if (await Task.WhenAny(paintedSplash.Task, Task.Delay(1200)) == paintedSplash.Task && await paintedSplash.Task
                && !view.IsDisposed)
            {
                Bitmap frame = await Capture(core);
                if (frame != null)
                {
                    if (view.IsDisposed) frame.Dispose();
                    else splashFrame(frame);
                }
            }
            loadingSplash = false;
            if (!view.IsDisposed) core.Navigate(home.AbsoluteUri);
        }

        private static async Task<Bitmap> Capture(CoreWebView2 core)
        {
            try
            {
                using (var buffer = new MemoryStream())
                {
                    await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, buffer);
                    buffer.Position = 0;
                    using (var image = Image.FromStream(buffer)) return new Bitmap(image);
                }
            }
            catch (ArgumentException) { return null; }
            catch (InvalidOperationException) { return null; }
            catch (System.Runtime.InteropServices.COMException) { return null; }
        }

        private bool IsLocal(string value)
        {
            Uri uri;
            return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == Uri.UriSchemeHttp
                && uri.Host == "127.0.0.1" && uri.Port == home.Port && uri.UserInfo.Length == 0;
        }

        private bool IsLocalBlob(string value)
        {
            return value.StartsWith("blob:", StringComparison.Ordinal) && IsLocal(value.Substring(5));
        }

        private static void OpenHttps(string value, Action<string> open)
        {
            Uri uri;
            if (Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == Uri.UriSchemeHttps
                && uri.UserInfo.Length == 0) open(uri.AbsoluteUri);
        }

        internal void LockThesis()
        {
            var core = view.CoreWebView2;
            if (core != null && IsLocal(core.Source)) core.PostWebMessageAsString("axis-lock-thesis");
        }

        public void Dispose() { view.Dispose(); }
    }
}
