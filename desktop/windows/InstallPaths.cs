using System;
using System.IO;
using System.Text.RegularExpressions;

namespace AxisEvo.Installation
{
    internal static class InstallPaths
    {
        // Package resources include Office document templates with [Content_Types].xml entries.
        private static readonly Regex Segment = new Regex(@"\A[A-Za-z0-9_.\[\]-]+\z");
        private static readonly Regex Reserved = new Regex(@"\A(?:CON|NUL|AUX|PRN|COM[1-9]|LPT[1-9])(?:\.|\z)", RegexOptions.IgnoreCase);

        internal static string Resolve(string root, string relative)
        {
            if (String.IsNullOrEmpty(relative) || relative.Length > 220)
                throw new IOException("Invalid manifest path");
            foreach (string segment in relative.Split('/'))
                if (!Segment.IsMatch(segment) || segment.EndsWith(".") || Reserved.IsMatch(segment))
                    throw new IOException("Invalid manifest path segment");
            return Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar));
        }

        internal static bool Exists(string path, bool file)
        {
            bool exists = false;
            for (string part = path; !String.IsNullOrEmpty(part); part = Path.GetDirectoryName(part))
            {
                FileAttributes attributes;
                try { attributes = File.GetAttributes(part); }
                catch (FileNotFoundException) { continue; }
                catch (DirectoryNotFoundException) { continue; }
                bool isFile = file && part == path;
                if ((attributes & FileAttributes.ReparsePoint) != 0
                    || ((attributes & FileAttributes.Directory) == 0) != isFile)
                    throw new IOException("Invalid installation path attributes");
                if (part == path) exists = true;
            }
            return exists;
        }
    }
}
