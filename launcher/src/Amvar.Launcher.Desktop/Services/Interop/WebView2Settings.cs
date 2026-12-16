using System.Runtime.InteropServices;
using System.Runtime.Versioning;

namespace Amvar.Launcher.Desktop.Services.Interop;

/// <summary>只关闭 WebView2 自带的链接状态栏和菜单，保留工作台的 contextmenu 事件。</summary>
[SupportedOSPlatform("windows")]
internal static class WebView2Settings
{
    public static void Apply(IntPtr coreWebView2)
    {
        var webView = (ICoreWebView2)Marshal.GetObjectForIUnknown(coreWebView2);
        try
        {
            var settings = webView.Settings;
            try
            {
                settings.IsStatusBarEnabled = 0;
                settings.AreDefaultContextMenusEnabled = 0;
            }
            finally { Marshal.ReleaseComObject(settings); }
        }
        finally { Marshal.ReleaseComObject(webView); }
    }

    // 按 WebView2.idl 保留 IUnknown 后的槽位顺序。Win32 BOOL 占 4 字节。
    [ComImport, Guid("76ECEACB-0462-4D94-AC83-423A6793775E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ICoreWebView2
    {
        ICoreWebView2Settings Settings { get; }
    }

    [ComImport, Guid("E562E4F0-D7FA-43AC-8D71-C05150499F00"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ICoreWebView2Settings
    {
        int IsScriptEnabled { get; set; }
        int IsWebMessageEnabled { get; set; }
        int AreDefaultScriptDialogsEnabled { get; set; }
        int IsStatusBarEnabled { get; set; }
        int AreDevToolsEnabled { get; set; }
        int AreDefaultContextMenusEnabled { get; set; }
    }
}
