using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Windows.Forms;

namespace AxisEvo.Desktop
{
    internal sealed class SplashAssets : Control
    {
        internal static readonly string[] Stages = {
            "核验本地账本", "加载记忆引擎", "启动隔离运行时", "载入工作台"
        };

        internal bool Dark;
        internal int Stage;
        internal string Notice;
        internal Bitmap FirstFrame;
        private Bitmap canvasFrame;
        private readonly Icon logo;
        private readonly Font title = new Font("Segoe UI", 28, FontStyle.Bold);
        private readonly Font caption = new Font("Microsoft YaHei UI", 11);

        internal SplashAssets(Icon logo, bool dark)
        {
            this.logo = logo;
            Dark = dark;
            Dock = DockStyle.Fill;
            DoubleBuffered = true;
            ResizeRedraw = true;
            AccessibleName = "Axis-Evo 启动画面";
        }

        internal void Reveal(Bitmap frame, Action done)
        {
            FirstFrame = frame;
            if (frame == null || !SystemInformation.IsMenuAnimationEnabled)
            {
                done();
                return;
            }
            var timer = new Timer { Interval = 16 };
            var elapsed = System.Diagnostics.Stopwatch.StartNew();
            EventHandler cancel = (sender, args) => timer.Dispose();
            Disposed += cancel;
            timer.Tick += delegate
            {
                blend = Math.Min(1, (float)elapsed.ElapsedMilliseconds / 220);
                Invalidate();
                if (blend < 1) return;
                timer.Dispose();
                Disposed -= cancel;
                done();
            };
            timer.Start();
        }

        internal void ShowCanvasFrame(Bitmap frame)
        {
            canvasFrame = frame;
            Invalidate();
            Update();
        }

        private float blend;

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            if (canvasFrame != null && Notice == null)
                g.DrawImage(canvasFrame, ClientRectangle);
            else
                DrawNative(g);
            if (FirstFrame != null && blend > 0)
                using (var opacity = new ImageAttributes())
                {
                    opacity.SetColorMatrix(new ColorMatrix { Matrix33 = blend });
                    g.DrawImage(FirstFrame, ClientRectangle, 0, 0, FirstFrame.Width, FirstFrame.Height,
                        GraphicsUnit.Pixel, opacity);
                }
        }

        private void DrawNative(Graphics g)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Color background = Dark ? Color.FromArgb(22, 24, 29) : Color.FromArgb(247, 241, 230);
            Color ink = Dark ? Color.FromArgb(244, 232, 208) : Color.FromArgb(61, 45, 46);
            Color accent = Dark ? Color.FromArgb(231, 184, 103) : Color.FromArgb(151, 81, 63);
            g.Clear(background);
            DrawSky(g, accent);
            int center = Width / 2;
            int top = Math.Max(36, Height / 2 - 126);
            if (logo != null) g.DrawIcon(logo, new Rectangle(center - 26, top, 52, 52));
            using (var text = new SolidBrush(ink))
            using (var muted = new SolidBrush(Color.FromArgb(170, ink)))
            using (var mark = new SolidBrush(accent))
            using (var format = new StringFormat { Alignment = StringAlignment.Center })
            {
                g.DrawString("Axis-Evo", title, text, center, top + 64, format);
                g.DrawString("本地工作台", caption, muted, center, top + 119, format);
                int track = Math.Min(264, Width - 48);
                g.FillRectangle(muted, center - track / 2, top + 155, track, 2);
                g.FillRectangle(mark, center - track / 2, top + 154, track * (Stage + 1) / 4, 4);
                string label = Notice ?? String.Format("{0:00} / 04    {1}", Stage + 1, Stages[Stage]);
                g.DrawString(label, caption, text, new RectangleF(24, top + 171, Width - 48, 82), format);
            }
        }

        private void DrawSky(Graphics g, Color accent)
        {
            float cx = Width * .5f, cy = Height * .48f;
            var random = new Random(348);
            if (Dark)
            {
                using (var line = new Pen(Color.FromArgb(36, accent)))
                using (var dust = new SolidBrush(Color.FromArgb(120, accent)))
                {
                    var saved = g.Save();
                    g.TranslateTransform(cx, cy);
                    g.RotateTransform(-16);
                    for (int ring = 0; ring < 4; ring++)
                    {
                        float rx = Width * (.32f + ring * .055f), ry = Height * (.18f + ring * .042f);
                        g.DrawEllipse(line, -rx, -ry, 2 * rx, 2 * ry);
                        for (int point = 0; point < 23; point++)
                        {
                            double angle = random.NextDouble() * Math.PI * 2;
                            float size = 1 + (float)random.NextDouble() * 3;
                            g.FillEllipse(dust, (float)Math.Cos(angle) * rx, (float)Math.Sin(angle) * ry, size, size);
                        }
                    }
                    g.Restore(saved);
                }
                return;
            }

            using (var warm = new SolidBrush(Color.FromArgb(42, accent)))
                for (int y = 0; y < Height; y += 8)
                    for (int x = 0; x < Width; x += 8)
                    {
                        double height = Height * (.61 + .11 * Math.Sin(x * .013) + .08 * Math.Cos(x * .025));
                        double cloud = 1 - Math.Abs(y - height) / Math.Max(1, Height * .24);
                        double centerCutout = Math.Min(1, Math.Abs(x - cx) / Math.Max(1, Width * .33));
                        float size = (float)(cloud * (2.8 + 2.1 * centerCutout) - random.NextDouble());
                        if (size > 0) g.FillEllipse(warm, x, y, size, size);
                    }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                title.Dispose();
                caption.Dispose();
                if (FirstFrame != null) FirstFrame.Dispose();
                if (canvasFrame != null) canvasFrame.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
