using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using AxisEvo.Installation;
using Microsoft.Win32.SafeHandles;

namespace AxisEvo.Desktop
{
    internal static class InstallRetirement
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 262144, RecursionLimit = 8 };
        private static readonly Regex FrontendName = new Regex(@"\A[A-Za-z0-9_./-]+\z");

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFile(string name, int access, int share, IntPtr security,
            int disposition, int flags, IntPtr template);

        public sealed class Manifest
        {
            public string product { get; set; }
            public string version { get; set; }
            public string[] frontendFiles { get; set; }
        }

        private static string AssetPath(string frontend, string relative)
        {
            if (relative == null || !FrontendName.IsMatch(relative))
                throw new IOException("Invalid frontend manifest path");
            return InstallPaths.Resolve(frontend, relative);
        }

        private static HashSet<string> ManifestPaths(string file, string frontend)
        {
            if (new FileInfo(file).Length > 262144) throw new IOException("Install manifest is too large");
            Manifest values = Json.Deserialize<Manifest>(File.ReadAllText(file));
            if (values == null || values.product != "Axis-Evo" || String.IsNullOrEmpty(values.version)
                || values.frontendFiles == null) throw new IOException("Invalid install manifest");
            var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string path in values.frontendFiles)
            {
                AssetPath(frontend, path);
                if (!paths.Add(path)) throw new IOException("Duplicate install manifest path");
            }
            return paths;
        }

        private static IEnumerable<string> LegacyPaths()
        {
            using (Stream file = Assembly.GetExecutingAssembly().GetManifestResourceStream("AxisEvo.M95Assets"))
            using (var reader = new StreamReader(file))
            {
                string line;
                while ((line = reader.ReadLine()) != null) if (line.Length > 0) yield return line;
            }
        }

        private static List<string> Probe(string frontend, IEnumerable<string> relativePaths)
        {
            var files = new List<string>();
            foreach (string relative in relativePaths)
            {
                string file = AssetPath(frontend, relative);
                if (!InstallPaths.Exists(file, true)) continue;
                using (SafeFileHandle probe = CreateFile(file, 0x10000, 7, IntPtr.Zero, 3, 0x200000, IntPtr.Zero))
                    if (probe.IsInvalid) throw new IOException("Cannot retire a locked frontend file");
                files.Add(file);
            }
            return files;
        }

        private static int Main(string[] args)
        {
            try
            {
                if (args.Length != 5 || (args[0] != "prepare" && args[0] != "retire")) return 1;
                string install = Path.GetFullPath(args[1]);
                foreach (string folder in new[] { "app", @"app\web\dist", "runtime" })
                    InstallPaths.Exists(Path.Combine(install, folder), false);
                string frontend = Path.Combine(install, @"app\web\dist");
                var next = ManifestPaths(args[2], frontend);
                foreach (string path in next) InstallPaths.Exists(AssetPath(frontend, path), true);
                if (args[0] == "prepare")
                {
                    string oldFile = Path.Combine(install, @"app\install-manifest.json");
                    IEnumerable<string> old = InstallPaths.Exists(oldFile, true) ? ManifestPaths(oldFile, frontend)
                        : args[4] == "0.1.0 Preview M9.5" ? LegacyPaths() : new string[0];
                    var retired = new List<string>();
                    foreach (string path in old) if (!next.Contains(path)) retired.Add(path);
                    Probe(frontend, retired);
                    File.WriteAllLines(args[3], retired);
                }
                else
                {
                    string[] plan = File.ReadAllLines(args[3]);
                    foreach (string path in plan)
                        if (next.Contains(path)) throw new IOException("Retirement overlaps the incoming install");
                    foreach (string file in Probe(frontend, plan))
                        if (InstallPaths.Exists(file, true)) File.Delete(file);
                }
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error.Message);
                return 1;
            }
        }
    }
}
