using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace AxisEvo.Desktop
{
    internal static class WindowsArguments
    {
        internal static string Quote(string value)
        {
            return "\"" + Regex.Replace(value, "(\\\\*)(\"|$)", match =>
                new string('\\', match.Groups[1].Length * 2) +
                (match.Groups[2].Length == 0 ? "" : "\\\"")) + "\"";
        }
    }

    internal static class MemoryCli
    {
        private static async Task PassInput(Stream input, Stream destination)
        {
            try
            {
                byte[] buffer = new byte[4096];
                int count;
                while ((count = await input.ReadAsync(buffer, 0, buffer.Length).ConfigureAwait(false)) > 0)
                {
                    await destination.WriteAsync(buffer, 0, count).ConfigureAwait(false);
                    await destination.FlushAsync().ConfigureAwait(false);
                }
            }
            catch (IOException) { } // Child closed stdin or the invoking client disconnected.
            finally { destination.Dispose(); }
        }

        private static int Main(string[] args)
        {
            string install = AppDomain.CurrentDomain.BaseDirectory;
            var info = new ProcessStartInfo
            {
                FileName = Path.Combine(install, "runtime", "python.exe"),
                Arguments = "-B -X utf8 -m web_api.memory " + String.Join(" ", Array.ConvertAll(args, WindowsArguments.Quote)),
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            try
            {
                using (Process child = Process.Start(info))
                {
                    Task stdout = child.StandardOutput.BaseStream.CopyToAsync(Console.OpenStandardOutput());
                    Task stderr = child.StandardError.BaseStream.CopyToAsync(Console.OpenStandardError());
                    Stream stdin = child.StandardInput.BaseStream;
                    Task.Run(() => PassInput(Console.OpenStandardInput(), stdin));
                    child.WaitForExit();
                    Task.WaitAll(stdout, stderr);
                    return child.ExitCode;
                }
            }
            catch (System.ComponentModel.Win32Exception)
            {
                Console.Error.WriteLine("Could not start the bundled axis-memory runtime.");
                return 1;
            }
        }
    }
}
