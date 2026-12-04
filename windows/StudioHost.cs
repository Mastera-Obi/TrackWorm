using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("TrackWorm")]
[assembly: AssemblyProduct("TrackWorm")]
[assembly: AssemblyCompany("TrackWorm contributors")]

internal sealed class StudioWindow : Form
{
    private readonly Uri startPage;
    private readonly string profileDirectory;
    private readonly string version;
    private readonly WebView2 web = new WebView2();
    internal int ExitStatus;

    internal StudioWindow(Uri uri, string profile, string releaseVersion)
    {
        startPage = uri;
        profileDirectory = profile;
        version = releaseVersion;
        Text = "TrackWorm";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.White;
        StartPosition = FormStartPosition.CenterScreen;
        var screen = Screen.FromPoint(Cursor.Position).WorkingArea;
        Size = new Size(Math.Min(1480, screen.Width * 94 / 100), Math.Min(950, screen.Height * 93 / 100));
        MinimumSize = new Size(Math.Min(680, screen.Width), Math.Min(480, screen.Height));
        web.Dock = DockStyle.Fill;
        Controls.Add(web);
        Shown += Initialize;
    }

    private bool LocalPage(Uri uri)
    {
        return uri.Scheme == startPage.Scheme && uri.Host == startPage.Host && uri.Port == startPage.Port;
    }

    private async void Initialize(object sender, EventArgs e)
    {
        try
        {
            var options = new CoreWebView2EnvironmentOptions("--disk-cache-size=67108864");
            var environment = await CoreWebView2Environment.CreateAsync(null, profileDirectory, options);
            await web.EnsureCoreWebView2Async(environment);
            if (IsDisposed) return;
            var core = web.CoreWebView2;
            core.Settings.UserAgent = core.Settings.UserAgent + " TrackWorm/" + version;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.NavigationStarting += (source, args) => {
                Uri target;
                if (Uri.TryCreate(args.Uri, UriKind.Absolute, out target) && LocalPage(target)) return;
                args.Cancel = true;
                if (args.IsUserInitiated) OpenExternal(target);
            };
            core.NewWindowRequested += (source, args) => {
                args.Handled = true;
                Uri target;
                if (args.IsUserInitiated && Uri.TryCreate(args.Uri, UriKind.Absolute, out target))
                    OpenExternal(target);
            };
            core.DownloadStarting += (source, args) => {
                using (var dialog = new SaveFileDialog()) {
                    dialog.Title = "另存生成文件";
                    dialog.FileName = Path.GetFileName(args.ResultFilePath);
                    dialog.OverwritePrompt = true;
                    if (dialog.ShowDialog(this) == DialogResult.OK) args.ResultFilePath = dialog.FileName;
                    else args.Cancel = true;
                    args.Handled = true;
                }
            };
            core.Navigate(startPage.AbsoluteUri);
        }
        catch (Exception error)
        {
            if (IsDisposed) return;
            Console.Error.WriteLine(error.Message);
            ExitStatus = 2;
            Close();
        }
    }

    private static void OpenExternal(Uri target)
    {
        if (target != null && target.Scheme == Uri.UriSchemeHttps)
            Process.Start(new ProcessStartInfo(target.AbsoluteUri) { UseShellExecute = true });
    }

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr context);

    [STAThread]
    private static int Main(string[] args)
    {
        Uri local;
        if (args.Length != 3 || !Uri.TryCreate(args[0], UriKind.Absolute, out local) ||
            local.Scheme != "http" || local.Host != "127.0.0.1") return 3;
        try {
            if (String.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString())) return 2;
        } catch (Exception error) {
            Console.Error.WriteLine(error.Message);
            return 2;
        }
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) { }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window = new StudioWindow(local, args[1], args[2])) {
            Application.Run(window);
            return window.ExitStatus;
        }
    }
}
