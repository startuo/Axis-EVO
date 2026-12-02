using System;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

namespace AxisEvo.Desktop
{
    internal sealed class SingleInstance : IDisposable
    {
        private readonly NamedPipeServerStream pipe;

        internal SingleInstance(string name, Action focus)
        {
            var security = new PipeSecurity();
            security.SetAccessRuleProtection(true, false);
            using (var identity = WindowsIdentity.GetCurrent())
                security.AddAccessRule(new PipeAccessRule(identity.User, PipeAccessRights.FullControl, AccessControlType.Allow));
            pipe = new NamedPipeServerStream(name, PipeDirection.In, 1, PipeTransmissionMode.Byte,
                PipeOptions.Asynchronous, 1, 1, security);
            _ = Listen(focus);
        }

        private async Task Listen(Action focus)
        {
            var signal = new byte[1];
            while (true)
            {
                try
                {
                    await pipe.WaitForConnectionAsync().ConfigureAwait(false);
                    if (await pipe.ReadAsync(signal, 0, 1).ConfigureAwait(false) == 1 && signal[0] == 1)
                        focus();
                    pipe.Disconnect();
                }
                catch (ObjectDisposedException) { return; }
                catch (IOException) { if (pipe.IsConnected) pipe.Disconnect(); }
            }
        }

        internal static void Activate(string name)
        {
            try
            {
                using (var client = new NamedPipeClientStream(".", name, PipeDirection.Out,
                    PipeOptions.None, TokenImpersonationLevel.Identification))
                {
                    client.Connect(2500);
                    uint serverPid;
                    if (GetNamedPipeServerProcessId(client.SafePipeHandle, out serverPid))
                        AllowSetForegroundWindow(serverPid);
                    client.WriteByte(1);
                }
            }
            catch (TimeoutException) { }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        public void Dispose() { pipe.Dispose(); }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetNamedPipeServerProcessId(SafePipeHandle handle, out uint pid);

        [DllImport("user32.dll")]
        private static extern bool AllowSetForegroundWindow(uint pid);
    }
}
