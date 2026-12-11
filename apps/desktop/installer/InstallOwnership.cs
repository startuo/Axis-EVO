using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using AxisEvo.Installation;

namespace AxisEvo.Installer
{
    internal sealed class InstallLock : IDisposable
    {
        private readonly Mutex mutex;

        internal InstallLock()
        {
            // All targets share the product's per-user shortcuts and uninstall registration.
            mutex = new Mutex(false, @"Local\AxisEvoSetup");
            try
            {
                if (!mutex.WaitOne(0))
                    throw new IOException("另一个 Axis-Evo 安装或卸载进程正在运行。");
            }
            catch (AbandonedMutexException) { } // Recheck the installed facts after a terminated owner.
            catch { mutex.Dispose(); throw; }
        }

        public void Dispose()
        {
            mutex.ReleaseMutex();
            mutex.Dispose();
        }
    }

    internal sealed class SfxTrailer
    {
        private const int Size = 56;
        internal long Offset;
        internal long Length;
        internal byte[] Sha256;

        internal static SfxTrailer Read(FileStream stream, string magic)
        {
            if (stream.Length < Size) return null;
            stream.Seek(-Size, SeekOrigin.End);
            var bytes = new byte[Size];
            if (stream.Read(bytes, 0, bytes.Length) != Size)
                throw new InvalidDataException("无法读取安装器尾标。");
            if (Encoding.ASCII.GetString(bytes, 48, 8) != magic) return null;
            long offset = BitConverter.ToInt64(bytes, 0);
            long length = BitConverter.ToInt64(bytes, 8);
            if (offset <= 0 || length <= 0 || length > stream.Length - Size || offset != stream.Length - Size - length)
                throw new InvalidDataException("安装器载荷边界异常。");
            var digest = new byte[32];
            Buffer.BlockCopy(bytes, 16, digest, 0, digest.Length);
            return new SfxTrailer { Offset = offset, Length = length, Sha256 = digest };
        }

        internal static void Append(Stream stream, string magic, byte[] content)
        {
            long offset = stream.Position;
            using (var writer = new BinaryWriter(stream, Encoding.UTF8, true))
            using (var sha = SHA256.Create())
            {
                writer.Write(content);
                writer.Write(offset);
                writer.Write((long)content.Length);
                writer.Write(sha.ComputeHash(content));
                writer.Write(Encoding.ASCII.GetBytes(magic));
            }
        }
    }

    internal static class InstallOwnership
    {
        internal const string Uninstaller = "Uninstall.exe";
        private const string Magic = "AXOWN001";
        private const int MaxBytes = 4 * 1024 * 1024;
        internal static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;

        internal static string Root(string directory)
        {
            string full = Path.GetFullPath(directory);
            string root = full.TrimEnd(Path.DirectorySeparatorChar);
            if (Names.Equals(Path.GetPathRoot(full).TrimEnd(Path.DirectorySeparatorChar), root))
                throw new IOException("请选择具体的安装目录。");
            string defaultState = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Axis-Evo", "Preview");
            if (Names.Equals(defaultState, root) || root.StartsWith(defaultState + "\\", StringComparison.OrdinalIgnoreCase))
                throw new IOException("安装目录不能位于 Axis-Evo 数据目录内。");
            InstallPaths.Exists(root, false);
            return root;
        }

        internal static string Resolve(string root, string relative)
        {
            string top = relative.Split('/')[0];
            if (Names.Equals(top, "Preview") || Names.Equals(top, Uninstaller))
                throw new InvalidDataException("安装文件与保留目录或卸载器冲突。");
            return InstallPaths.Resolve(root, relative);
        }

        internal static Dictionary<string, byte[]> Read(string root)
        {
            string path = Path.Combine(root, Uninstaller);
            if (!InstallPaths.Exists(path, true)) return null;
            using (var stream = File.OpenRead(path))
            {
                SfxTrailer tail = SfxTrailer.Read(stream, Magic);
                if (tail == null) return null;
                if (tail.Length > MaxBytes) throw new InvalidDataException("安装文件清单超出大小限制。");
                stream.Seek(tail.Offset, SeekOrigin.Begin);
                byte[] contents;
                using (var reader = new BinaryReader(stream, Encoding.UTF8, true))
                    contents = reader.ReadBytes((int)tail.Length);
                using (var sha = SHA256.Create())
                    if (contents.Length != tail.Length || !sha.ComputeHash(contents).SequenceEqual(tail.Sha256))
                        throw new InvalidDataException("安装文件清单校验失败。");
                using (var body = new MemoryStream(contents))
                using (var reader = new BinaryReader(body, new UTF8Encoding(false, true)))
                {
                    if (!Names.Equals(root, reader.ReadString()))
                        throw new InvalidDataException("安装文件清单与所选目录不符。");
                    int count = reader.ReadInt32();
                    if (count < 1 || count > contents.Length / 33) throw new InvalidDataException("安装文件清单大小无效。");
                    var files = new Dictionary<string, byte[]>(count, Names);
                    for (int i = 0; i < count; i++)
                    {
                        string relative = reader.ReadString();
                        Resolve(root, relative);
                        byte[] digest = reader.ReadBytes(32);
                        if (digest.Length != 32 || files.ContainsKey(relative))
                            throw new InvalidDataException("安装文件清单无效。");
                        files.Add(relative, digest);
                    }
                    if (body.Position != body.Length) throw new InvalidDataException("安装文件清单长度无效。");
                    return files;
                }
            }
        }

        internal static void Publish(string root, string setup, long stubLength, Dictionary<string, byte[]> files)
        {
            byte[] contents;
            using (var body = new MemoryStream())
            using (var writer = new BinaryWriter(body))
            {
                writer.Write(root);
                writer.Write(files.Count);
                foreach (var file in files.OrderBy(item => item.Key, Names))
                {
                    writer.Write(file.Key);
                    writer.Write(file.Value);
                }
                contents = body.ToArray();
            }
            if (contents.Length > MaxBytes) throw new InvalidDataException("安装文件清单超出大小限制。");
            string target = Path.Combine(root, Uninstaller);
            string temporary = Path.Combine(root, ".axis-uninstaller-" + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                using (var source = File.OpenRead(setup))
                using (var output = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write))
                {
                    byte[] buffer = new byte[64 * 1024];
                    long remaining = stubLength;
                    while (remaining > 0)
                    {
                        int count = source.Read(buffer, 0, (int)Math.Min(buffer.Length, remaining));
                        if (count == 0) throw new EndOfStreamException("卸载器生成提前结束。");
                        output.Write(buffer, 0, count);
                        remaining -= count;
                    }
                    SfxTrailer.Append(output, Magic, contents);
                    output.Flush(true);
                }
                Replace(temporary, target);
            }
            finally { File.Delete(temporary); }
        }

        internal static void Replace(string source, string target)
        {
            if (InstallPaths.Exists(target, true)) File.Replace(source, target, null);
            else File.Move(source, target);
        }

        internal static void Retire(string root, Dictionary<string, byte[]> previous, Dictionary<string, byte[]> incoming)
        {
            if (previous == null) return;
            var removable = new List<KeyValuePair<string, byte[]>>();
            foreach (var file in previous)
            {
                if (incoming != null && incoming.ContainsKey(file.Key)) continue;
                string target = Resolve(root, file.Key);
                if (InstallPaths.Exists(target, true)) removable.Add(new KeyValuePair<string, byte[]>(target, file.Value));
            }
            using (var sha = SHA256.Create())
            {
                foreach (var file in removable)
                {
                    if (!InstallPaths.Exists(file.Key, true)) continue;
                    bool matches;
                    using (var stream = File.OpenRead(file.Key)) matches = sha.ComputeHash(stream).SequenceEqual(file.Value);
                    if (matches && InstallPaths.Exists(file.Key, true)) File.Delete(file.Key);
                }
            }
        }
    }
}
