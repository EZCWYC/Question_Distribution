// 桌面版答题客户端（C# / WinForms / WebView2）
// 单文件 exe：内嵌 WebView2 SDK 托管 DLL 与原生 Loader；支持服务端生成的“追加内嵌 HTML”格式：
//   [客户端 stub 原始 exe][UTF-8 HTML 字节][8字节小端 HTML 长度]['QDEMBEDHTML00001']
// 服务端把生成的客户端 HTML 追加到本 exe 末尾即可得到某个服务器专用的单文件客户端 exe。
// 页面收到服务端“客户端防截屏”开关时写入 window.__qdPreventScreenshot；本程序轮询该标志，
// 调用 Windows SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE / WDA_MONITOR) 把窗口从截屏/录屏中排除。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace QDClient
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            if (args != null && args.Length >= 2 && args[0] == "--watchdog")
                return Watchdog.Run(args);
            AntiDebug.Enforce();
            AppDomain.CurrentDomain.AssemblyResolve += ResolveManagedAssembly;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try
            {
                PrepareNativeLoader();
            }
            catch (Exception ex)
            {
                MessageBox.Show("初始化客户端组件失败：" + ex.Message, "信息技术测试 · 答题客户端",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 3;
            }
            return RunApplication(args);
        }

        // 独立且禁止内联：确保 AssemblyResolve 已注册后再让 CLR 解析 WebView2 程序集
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static int RunApplication(string[] args)
        {
            string htmlPath = null;
            try
            {
                htmlPath = ClientPayload.ResolveHtmlPath(args);
            }
            catch (Exception ex)
            {
                MessageBox.Show("读取内嵌客户端失败：" + ex.Message, "信息技术测试 · 答题客户端",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }
            if (string.IsNullOrEmpty(htmlPath))
            {
                MessageBox.Show(
                    "没有找到客户端 HTML。\n\n服务端直接生成的客户端 exe 已内嵌 HTML；若运行的是空白模板，请把老师生成的 client_*.html 放在本程序同目录，或把 HTML 拖到本程序上打开。",
                    "信息技术测试 · 答题客户端", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 2;
            }
            Watchdog.Start();
            Application.Run(new MainForm(htmlPath));
            return 0;
        }

        private static Assembly ResolveManagedAssembly(object sender, ResolveEventArgs args)
        {
            string name;
            try { name = new AssemblyName(args.Name).Name; }
            catch { return null; }
            if (name == "Microsoft.Web.WebView2.Core")
                return LoadResourceAssembly("QDClient.WebView2.Core.dll");
            if (name == "Microsoft.Web.WebView2.WinForms")
                return LoadResourceAssembly("QDClient.WebView2.WinForms.dll");
            return null;
        }

        private static Assembly LoadResourceAssembly(string resourceName)
        {
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName))
            {
                if (s == null) return null;
                byte[] data = new byte[s.Length];
                int off = 0;
                while (off < data.Length)
                {
                    int n = s.Read(data, off, data.Length - off);
                    if (n <= 0) break;
                    off += n;
                }
                return Assembly.Load(data);
            }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr LoadLibraryW(string file);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectoryW(string path);

        private static void PrepareNativeLoader()
        {
            byte[] bytes = ReadResourceBytes("QDClient.WebView2Loader.dll");
            string dir = Path.Combine(Path.GetTempPath(), "QDClientNative");
            Directory.CreateDirectory(dir);
            string target = Path.Combine(dir, "WebView2Loader.dll");
            if (!File.Exists(target) || new FileInfo(target).Length != bytes.Length)
            {
                string tmp = target + ".tmp" + Process.GetCurrentProcess().Id;
                File.WriteAllBytes(tmp, bytes);
                try
                {
                    if (File.Exists(target)) File.Delete(target);
                    File.Move(tmp, target);
                }
                catch
                {
                    target = tmp; // 已有进程占用旧文件时使用本次的新文件
                }
            }
            SetDllDirectoryW(dir);
            IntPtr h = LoadLibraryW(target);
            if (h == IntPtr.Zero)
                throw new InvalidOperationException("无法加载 WebView2Loader.dll（错误码 " + Marshal.GetLastWin32Error() + "）");
        }

        private static byte[] ReadResourceBytes(string resourceName)
        {
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName))
            {
                if (s == null) throw new FileNotFoundException("缺少内嵌资源：" + resourceName);
                byte[] data = new byte[s.Length];
                int off = 0;
                while (off < data.Length)
                {
                    int n = s.Read(data, off, data.Length - off);
                    if (n <= 0) break;
                    off += n;
                }
                return data;
            }
        }
    }

    internal static class ClientPayload
    {
        public const string MagicText = "QDEMBEDHTML00001";
        private const int FooterSize = 16 + 8;

        public static string ResolveHtmlPath(string[] args)
        {
            string embedded = TryExtractEmbeddedHtml();
            if (embedded != null) return embedded;
            string explicitPath = FindExplicitHtml(args);
            if (explicitPath != null) return explicitPath;
            string baseDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            List<string> dirs = new List<string>();
            if (!string.IsNullOrEmpty(baseDir))
            {
                dirs.Add(baseDir);
                dirs.Add(Path.Combine(baseDir, "generated"));
            }
            dirs.Add(Directory.GetCurrentDirectory());
            string best = null;
            DateTime bestTime = DateTime.MinValue;
            foreach (string d in dirs)
            {
                try
                {
                    if (!Directory.Exists(d)) continue;
                    foreach (string f in Directory.GetFiles(d, "client_*.html"))
                    {
                        DateTime t = File.GetLastWriteTimeUtc(f);
                        if (best == null || t > bestTime)
                        {
                            best = f;
                            bestTime = t;
                        }
                    }
                }
                catch { }
            }
            return best;
        }

        private static string FindExplicitHtml(string[] args)
        {
            if (args == null) return null;
            foreach (string arg in args)
            {
                if (string.IsNullOrEmpty(arg) || arg.StartsWith("-")) continue;
                try
                {
                    string ext = Path.GetExtension(arg);
                    if (!string.Equals(ext, ".html", StringComparison.OrdinalIgnoreCase)
                        && !string.Equals(ext, ".htm", StringComparison.OrdinalIgnoreCase)) continue;
                    string full = Path.GetFullPath(arg);
                    if (File.Exists(full)) return full;
                }
                catch { }
            }
            return null;
        }

        private static string TryExtractEmbeddedHtml()
        {
            string exePath = Assembly.GetExecutingAssembly().Location;
            byte[] htmlBytes = null;
            using (FileStream fs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            {
                long len = fs.Length;
                if (len < FooterSize) return null;
                fs.Seek(len - FooterSize, SeekOrigin.Begin);
                byte[] footer = ReadExact(fs, FooterSize);
                string magic = Encoding.ASCII.GetString(footer, 8, 16);
                if (magic != MagicText) return null;
                ulong htmlLen = BitConverter.ToUInt64(footer, 0);
                if (htmlLen == 0 || (long)htmlLen > len - FooterSize) return null;
                fs.Seek(len - FooterSize - (long)htmlLen, SeekOrigin.Begin);
                htmlBytes = ReadExact(fs, (int)htmlLen);
            }
            string dir = Path.Combine(Path.GetTempPath(), "QDClientEmbedded");
            Directory.CreateDirectory(dir);
            string hash;
            using (SHA256 sha = SHA256.Create())
            {
                byte[] digest = sha.ComputeHash(htmlBytes);
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < 12; i++) sb.Append(digest[i].ToString("x2"));
                hash = sb.ToString();
            }
            string target = Path.Combine(dir, "client_" + hash + ".html");
            if (!File.Exists(target) || new FileInfo(target).Length != htmlBytes.Length)
            {
                string tmp = target + ".tmp" + Process.GetCurrentProcess().Id;
                File.WriteAllBytes(tmp, htmlBytes);
                try
                {
                    if (File.Exists(target)) File.Delete(target);
                    File.Move(tmp, target);
                }
                catch
                {
                    target = tmp;
                }
            }
            return target;
        }

        private static byte[] ReadExact(Stream s, int count)
        {
            byte[] data = new byte[count];
            int off = 0;
            while (off < count)
            {
                int n = s.Read(data, off, count - off);
                if (n <= 0) throw new EndOfStreamException();
                off += n;
            }
            return data;
        }
    }

    internal static class AntiDebug
    {
        [DllImport("kernel32.dll")]
        private static extern bool IsDebuggerPresent();

        [DllImport("kernel32.dll")]
        private static extern bool CheckRemoteDebuggerPresent(IntPtr hProcess, ref bool isDebuggerPresent);

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("ntdll.dll")]
        private static extern int NtQueryInformationProcess(
            IntPtr processHandle, int infoClass, IntPtr info, int infoLength, out int returnLength);

        public static bool IsDebugging()
        {
            try
            {
                if (Debugger.IsAttached || Debugger.IsLogging()) return true;
                if (IsDebuggerPresent()) return true;
                bool remote = false;
                if (CheckRemoteDebuggerPresent(GetCurrentProcess(), ref remote) && remote) return true;
                IntPtr process = GetCurrentProcess();
                IntPtr buf = Marshal.AllocHGlobal(IntPtr.Size);
                try
                {
                    int retLen;
                    // ProcessDebugPort (7)：非 0 表示有调试器
                    Marshal.WriteIntPtr(buf, IntPtr.Zero);
                    int status = NtQueryInformationProcess(process, 7, buf, IntPtr.Size, out retLen);
                    if (status == 0 && Marshal.ReadIntPtr(buf) != IntPtr.Zero) return true;
                    // ProcessDebugObjectHandle (0x1e)：非 0 表示存在调试对象
                    Marshal.WriteIntPtr(buf, IntPtr.Zero);
                    status = NtQueryInformationProcess(process, 0x1e, buf, IntPtr.Size, out retLen);
                    if (status == 0 && Marshal.ReadIntPtr(buf) != IntPtr.Zero) return true;
                    // ProcessDebugFlags (0x1f)：0 表示正在被调试（1 为未调试）
                    Marshal.WriteInt32(buf, 1);
                    status = NtQueryInformationProcess(process, 0x1f, buf, 4, out retLen);
                    if (status == 0 && Marshal.ReadInt32(buf) == 0) return true;
                }
                finally
                {
                    Marshal.FreeHGlobal(buf);
                }
            }
            catch { }
            return false;
        }

        public static void Enforce()
        {
            if (!IsDebugging()) return;
            try { Process.GetCurrentProcess().Kill(); } catch { }
            Environment.Exit(1);
        }
    }

    internal static class Watchdog
    {
        public static bool SelfDebugged = false;

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool DebugActiveProcess(uint processId);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool WaitForDebugEvent(IntPtr debugEvent, uint milliseconds);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool ContinueDebugEvent(uint processId, uint threadId, uint status);

        private static string EventName(int pid)
        {
            return "Local\\QDClientGuard_" + pid.ToString();
        }

        public static void Start()
        {
            try
            {
                string exe = Assembly.GetExecutingAssembly().Location;
                ProcessStartInfo psi = new ProcessStartInfo(exe, "--watchdog " + Process.GetCurrentProcess().Id);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                using (EventWaitHandle ready = new EventWaitHandle(
                    false, EventResetMode.ManualReset, EventName(Process.GetCurrentProcess().Id)))
                {
                    Process.Start(psi);
                    try { SelfDebugged = ready.WaitOne(3000); }
                    catch { SelfDebugged = false; }
                }
            }
            catch { }
        }

        // 独立看门狗进程：自己作为父进程的唯一调试器占用调试端口（DebugActiveProcess），
        // 外部调试器（x64dbg 等）再附加时会被 Windows 拒绝（一个进程只能有一个调试器）；
        // 看门狗持续泵调试事件让父进程正常运行。如果 x64dbg 等直接以调试方式启动父进程，
        // 父进程启动时的 AntiDebug.Enforce() 会先检测到调试器并退出。
        public static int Run(string[] args)
        {
            int pid;
            if (args == null || args.Length < 2 || !int.TryParse(args[1], out pid) || pid <= 0) return 2;
            EventWaitHandle ready = null;
            try
            {
                try { ready = EventWaitHandle.OpenExisting(EventName(pid)); }
                catch { ready = null; }
                if (!DebugActiveProcess((uint)pid)) return 1;
                if (ready != null)
                {
                    try { ready.Set(); } catch { }
                }
                IntPtr buf = Marshal.AllocHGlobal(256);
                try
                {
                    while (true)
                    {
                        if (!WaitForDebugEvent(buf, 200))
                        {
                            // 等待下一个调试事件（父进程退出时会收到 EXIT_PROCESS_DEBUG_EVENT）
                            continue;
                        }
                        int code = Marshal.ReadInt32(buf, 0);
                        uint eventPid = (uint)Marshal.ReadInt32(buf, 4);
                        uint eventTid = (uint)Marshal.ReadInt32(buf, 8);
                        if (code == 5) break; // EXIT_PROCESS_DEBUG_EVENT
                        uint status = 0x00010002; // DBG_CONTINUE
                        if (code == 1) // EXCEPTION_DEBUG_EVENT
                        {
                            int exceptionCode = Marshal.ReadInt32(buf, 12);
                            if (exceptionCode != unchecked((int)0x80000003)) // 非断点异常交还系统处理
                                status = 0x80010001; // DBG_EXCEPTION_NOT_HANDLED
                        }
                        ContinueDebugEvent(eventPid, eventTid, status);
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(buf);
                }
            }
            finally
            {
                if (ready != null) ready.Close();
            }
            return 0;
        }
    }

    internal sealed class MainForm : Form
    {
        private const string BaseTitle = "信息技术测试 · 答题客户端";
        private const uint WDA_NONE = 0x0;
        private const uint WDA_MONITOR = 0x1;
        private const uint WDA_EXCLUDEFROMCAPTURE = 0x11;

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);

        private readonly string _htmlPath;
        private readonly WebView2 _webView;
        private readonly System.Windows.Forms.Timer _timer;
        private bool _guardEnabled;
        private bool _guardOk;
        private int _guardTick;

        public MainForm(string htmlPath)
        {
            _htmlPath = htmlPath;
            Text = BaseTitle;
            Width = 1180;
            Height = 880;
            StartPosition = FormStartPosition.CenterScreen;
            _webView = new WebView2();
            _webView.Dock = DockStyle.Fill;
            Controls.Add(_webView);
            _timer = new System.Windows.Forms.Timer();
            _timer.Interval = 120;
            _timer.Tick += OnTimerTick;
            Shown += delegate { ApplyGuard(_guardEnabled); };
            Load += async delegate { await InitializeWebViewAsync(); };
            FormClosing += delegate { _timer.Stop(); ApplyGuard(false); };
        }

        private async Task InitializeWebViewAsync()
        {
            try
            {
                string userData = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "QDClient", "WebView2");
                Directory.CreateDirectory(userData);
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData);
                await _webView.EnsureCoreWebView2Async(env);
                _webView.CoreWebView2.Settings.AreDevToolsEnabled = false;
                _webView.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
                _webView.CoreWebView2.Settings.IsStatusBarEnabled = false;
                _webView.CoreWebView2.Navigate(new Uri(_htmlPath).AbsoluteUri);
                _timer.Start();
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "无法启动内嵌浏览器组件（WebView2 Runtime）：\n" + ex.Message
                    + "\n\n请确认系统已安装 Microsoft Edge / WebView2 Runtime 后重试。",
                    BaseTitle, MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        private async void OnTimerTick(object sender, EventArgs e)
        {
            try
            {
                _guardTick++;
                if (_guardTick >= 8)
                {
                    _guardTick = 0;
                    // 已被看门狗作为唯一调试器占用调试端口时，IsDebuggerPresent 会为真（那是看门狗自己）；
                    // 此时跳过自检，外部调试器无法附加。看门狗未启动成功时才在运行期持续自检。
                    if (!Watchdog.SelfDebugged) AntiDebug.Enforce();
                }
                if (_webView.CoreWebView2 == null) return;
                string result = await _webView.ExecuteScriptAsync("window.__qdPreventScreenshot === true");
                bool enabled = string.Equals(result, "true", StringComparison.OrdinalIgnoreCase);
                if (enabled != _guardEnabled)
                {
                    _guardEnabled = enabled;
                    ApplyGuard(enabled);
                }
            }
            catch { }
        }

        private void ApplyGuard(bool enabled)
        {
            try
            {
                if (!IsHandleCreated) return;
                if (enabled)
                {
                    _guardOk = SetWindowDisplayAffinity(Handle, WDA_EXCLUDEFROMCAPTURE)
                               || SetWindowDisplayAffinity(Handle, WDA_MONITOR);
                }
                else
                {
                    SetWindowDisplayAffinity(Handle, WDA_NONE);
                    _guardOk = false;
                }
                Text = BaseTitle + (enabled && _guardOk ? "（防截屏已开启）" : "");
            }
            catch { }
        }
    }
}
