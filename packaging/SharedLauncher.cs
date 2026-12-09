using System;
using System.Diagnostics;
using System.IO;

internal static class SharedLauncher
{
    private static string GetEnv(string name)
    {
        return Environment.GetEnvironmentVariable(name) ?? "";
    }

    private static bool HasMain(string directory)
    {
        return !string.IsNullOrEmpty(directory)
            && File.Exists(Path.Combine(directory, "main.py"))
            && Directory.Exists(Path.Combine(directory, "app"));
    }

    private static string FindHome()
    {
        string configured = GetEnv("KOALA_HOME");
        if (HasMain(configured)) return Path.GetFullPath(configured);
        configured = GetEnv("KOALA_APP_DIR");
        if (HasMain(configured)) return Path.GetFullPath(configured);

        string current = Directory.GetCurrentDirectory();
        if (HasMain(current)) return Path.GetFullPath(current);

        DirectoryInfo directory = new DirectoryInfo(AppContext.BaseDirectory);
        while (directory != null)
        {
            if (HasMain(directory.FullName)) return directory.FullName;
            directory = directory.Parent;
        }
        throw new InvalidOperationException(
            "Koala News source/app directory not found. Set KOALA_HOME to the folder containing main.py and app/.");
    }

    private static string FindPython(string home)
    {
        string explicitPython = GetEnv("KOALA_PYTHON");
        if (!string.IsNullOrEmpty(explicitPython)) return explicitPython;

        string venv = GetEnv("KOALA_VENV");
        if (string.IsNullOrEmpty(venv)) venv = Path.Combine(home, ".venv");
        string pythonw = Path.Combine(venv, "Scripts", "pythonw.exe");
        if (File.Exists(pythonw)) return pythonw;
        string python = Path.Combine(venv, "Scripts", "python.exe");
        if (File.Exists(python)) return python;
        throw new InvalidOperationException(
            "Python virtual environment not found. Run setup.bat or set KOALA_VENV / KOALA_PYTHON.");
    }

    private static string Quote(string value)
    {
        if (value.Length == 0) return "\"\"";
        bool needsQuotes = false;
        foreach (char character in value)
        {
            if (char.IsWhiteSpace(character) || character == '"') needsQuotes = true;
        }
        if (!needsQuotes) return value;
        return "\"" + value.Replace("\"", "\\\"") + "\"";
    }

    private static int Main(string[] args)
    {
        try
        {
            string home = FindHome();
            string python = FindPython(home);
            string mainPy = Path.Combine(home, "main.py");
            string arguments = Quote(mainPy);
            foreach (string argument in args) arguments += " " + Quote(argument);

            ProcessStartInfo start = new ProcessStartInfo(python, arguments)
            {
                WorkingDirectory = home,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using (Process process = Process.Start(start))
            {
                if (process == null) throw new InvalidOperationException("Could not start Python.");
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception exc)
        {
            // This is a Windows GUI launcher: report startup errors to a log
            // rather than silently swallowing them.
            try
            {
                string log = Path.Combine(Path.GetTempPath(), "koala-news-shared-launcher.log");
                File.AppendAllText(log, DateTimeOffset.Now + " " + exc + Environment.NewLine);
            }
            catch { }
            return 1;
        }
    }
}
