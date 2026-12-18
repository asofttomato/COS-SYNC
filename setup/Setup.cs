using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

internal class Setup {
    static string here=AppDomain.CurrentDomain.BaseDirectory;
    static string caption="COS-SYNC  ·  安装与更新";
    static string RootOf(string folder){return new DirectoryInfo(folder).Parent.Parent.FullName;}
    static string Q(string v){return "\""+v+"\"";}
    static bool Ask(string text) {return MessageBox.Show(text,caption,MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)==DialogResult.Yes;}
    static void Require(bool ok,string message){if(!ok)throw new InvalidDataException(message);}
    static ZipArchive Verified(string path){
        const int size=384;
        long length=new FileInfo(path).Length;
        Require(length>size&&length<=512L*1024*1024,"更新包大小异常。");
        var bytes=File.ReadAllBytes(path);
        var sig=new byte[size];
        Buffer.BlockCopy(bytes,bytes.Length-size,sig,0,size);
        using(var rsa=new RSACryptoServiceProvider(new CspParameters(24)))
        using(var key=new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("public.xml")))
        using(var sha=SHA256.Create()){
            rsa.PersistKeyInCsp=false; rsa.FromXmlString(key.ReadToEnd());
            Require(rsa.VerifyHash(sha.ComputeHash(bytes,0,bytes.Length-size),CryptoConfig.MapNameToOID("SHA256"),sig),
                    "签名无效或更新包已损坏，未执行安装。");
        }
        return new ZipArchive(new MemoryStream(bytes,0,bytes.Length-size,false),ZipArchiveMode.Read);
    }
    static string ReadVersion(ZipArchive zip){
        using(var f=new StreamReader(zip.GetEntry("release.txt").Open())){
            string s=f.ReadToEnd().Trim();
            Require(Regex.IsMatch(s,@"^[0-9]+\.[0-9]+\.[0-9]+$"),"非法版本号。");
            return s;
        }
    }
    static void Normal(string root){
        for(var d=new DirectoryInfo(root); d!=null;d=d.Parent)
            Require(!d.Exists||!d.Attributes.HasFlag(FileAttributes.ReparsePoint),"安装路径不允许包含链接或重定向。");
    }
    static string Extract(ZipArchive zip,string home,string version){
        string parent=Path.Combine(home,"Releases");
        Normal(parent);
        Directory.CreateDirectory(parent);
        string target=Path.Combine(parent,version);
        string stage=Path.Combine(parent,"stage-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(stage);
        var names=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long total=0;
        foreach(var e in zip.Entries){
            var rel=e.FullName;
            Require(Regex.IsMatch(rel,@"^[a-zA-Z0-9_./-]+$")&&!rel.Split('/').Any(p=>p==""||p=="."||p=="..")&&names.Add(rel),"更新包路径无效。");
            total+=e.Length;
            Require(total<=1024L*1024*1024,"解压大小异常。");
            var dest=Path.Combine(stage,rel);
            Directory.CreateDirectory(Path.GetDirectoryName(dest));
            using(var input=e.Open())using(var output=new FileStream(dest,FileMode.CreateNew))input.CopyTo(output);
        }
        foreach(string req in new[]{"COS-SYNC.exe","COS-Setup.exe","runtime/python/python.exe","runtime/rclone.exe","core/deploy.py","core/bridge.py","core/worker.py"})
            Require(names.Contains(req),"缺少必要组件 "+req);
        if(Directory.Exists(target)){
            Normal(target);
            // A prior attempt may have stopped after extraction. Never overwrite it.
            Require(!File.Exists(Path.Combine(target,"COS-SYNC.exe")) || File.Exists(Path.Combine(target,"release.txt")),
                    "目标不是 COS-SYNC 的版本目录。");
            Directory.Move(target,stage+"-previous");
        }
        Directory.Move(stage,target);
        return target;
    }
    static void Activate(string target){
        using(var probe=Process.Start(new ProcessStartInfo(Path.Combine(target,"COS-SYNC.exe"),"--preflight"){
            WorkingDirectory=target,UseShellExecute=false,CreateNoWindow=true})){
            Require(probe.WaitForExit(20000)&&probe.ExitCode==0,"新客户端预检失败，未切换版本。");
        }
        var info=new ProcessStartInfo(Path.Combine(target,@"runtime\python\python.exe"),@"-B core\deploy.py"){
            WorkingDirectory=target, UseShellExecute=false, CreateNoWindow=true,RedirectStandardError=true,StandardErrorEncoding=Encoding.UTF8
        };
        using(var p=Process.Start(info)){
            string error=p.StandardError.ReadToEnd();p.WaitForExit();
            Require(p.ExitCode==0,"未完成升级。请确认同步已停止，检查安装目录及权限后重试。\n"+error);
        }
    }
    static string Choose(){
        string suggested=Directory.Exists(@"D:\")?@"D:\cos-sync":Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"COS-Sync");
        if(Ask("使用以下程序目录？\n\n"+suggested+"\n\n已安装 2.1.0 时请选择原程序目录，保留云端连接与历史。新装请选择空目录。\n选择“否”可浏览其他目录。"))return suggested;
        using(var b=new FolderBrowserDialog{Description="选择原程序目录或新建空目录，不要选同步数据目录",SelectedPath=suggested})
            return b.ShowDialog()==DialogResult.OK?b.SelectedPath:null;
    }
    static void CheckHome(string home){
        Require(Path.IsPathRooted(home) && home.Length>3&&!home.StartsWith(@"\\"),"请选择本地非根目录。");
        Normal(home);
        foreach(var part in new[]{"Config","Cache","Logs","Recovery","Releases"}) Normal(Path.Combine(home,part));
        if(!Directory.Exists(home))return;
        Require(File.Exists(Path.Combine(home,@"Config\desktop.json"))||File.Exists(Path.Combine(home,@"Config\device.json"))||
            Directory.EnumerateFileSystemEntries(home).All(x=>new[]{"Config","Cache","Logs","Recovery","Releases"}.Contains(Path.GetFileName(x))),"新安装请选择空目录，升级请选择包含 Config 的原程序目录。");
    }
    [STAThread]
    static int Main(string[] args){
        bool verify=args.Length==2&&args[0]=="--verify";
        bool extract=args.Length==3&&args[0]=="--test-extract";
        bool update=args.Length==3&&args[0]=="--update";
        bool cli=verify||extract;
        string restart=null;
        try{
            bool first;
            using(var mutex=new Mutex(true,@"Local\COSSyncSetup300",out first)){
                Require(first,"已有更新程序正在运行。");
                if(update){
                    restart=Path.Combine(here,"COS-SYNC.exe");
                    int pid=int.Parse(args[2]);
                    try{using(var p=Process.GetProcessById(pid)) Require(p.WaitForExit(15000),"请退出客户端后重试。");}catch(ArgumentException){}
                }
                var file=(cli||update)?args[1]:Path.Combine(here,"COS-SYNC.cosupdate");
                using(var zip=Verified(file)){
                    string v=ReadVersion(zip);
                    if(verify)return 0;
                    if(extract){Require(!Directory.Exists(args[2]),"测试目录已存在");Extract(zip,args[2],v);return 0;}
                    string home=update?RootOf(here):Choose();
                    if(home==null)return 0;
                    home=Path.GetFullPath(home);
                    CheckHome(home);
                    if(update)Require(new Version(v)>new Version(new DirectoryInfo(here).Name),"请选择高于当前版本的更新包。");
                    else {
                        Mutex m;
                        if(Mutex.TryOpenExisting(@"Local\COSSyncDesktop3",out m)){
                            m.Dispose();throw new Exception("已有 3.x 客户端，请从程序内更新，或先退出托盘。");
                        }
                    }
                    string active=Path.Combine(home,@"Config\desktop.json");
                    if(File.Exists(active)&&!File.Exists(Path.Combine(home,@"Config\updating.json"))){
                        var json=new System.Web.Script.Serialization.JavaScriptSerializer();
                        var c=json.Deserialize<Dictionary<string,object>>(File.ReadAllText(active));
                        Require(new Version(v)>new Version((string)c["release"]),"当前已安装相同或更新的版本。");
                    }
                    if(!Ask("已验证更新包签名。安装 COS-SYNC "+v+" 到\n"+home+" ？\n\n请先等待同步结束。首次安装或从 2.1.0 升级后将暂停同步，核对后再恢复。"))return 0;
                    var target=Extract(zip,home,v);
                    Activate(target);
                    restart=Path.Combine(target,"COS-SYNC.exe");
                    MessageBox.Show("安装成功。请用程序目录下的 COS-SYNC 快捷方式启动。\n首次升级请核对目录和桶名后恢复同步。",caption);
                }
            }
            return 0;
        }catch(Exception ex){
            if(!cli) MessageBox.Show(ex.Message,caption,MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        }finally{
            if(restart!=null&&File.Exists(restart))Process.Start(restart);
        }
    }
}
