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
using System.Web.Script.Serialization;
using Microsoft.Win32;

internal class Setup {
    static string here=AppDomain.CurrentDomain.BaseDirectory;
    const string caption="COS-SYNC · 安装、升级与卸载";
    const string registration=@"Software\Microsoft\Windows\CurrentVersion\Uninstall\COS-SYNC";
    const string runKey=@"Software\Microsoft\Windows\CurrentVersion\Run";
    static string RootOf(string folder){return new DirectoryInfo(folder).Parent.Parent.FullName;}
    static string Q(string v){return "\""+v+"\"";}
    static bool Ask(string text) {return MessageBox.Show(text,caption,MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)==DialogResult.Yes;}
    static void Require(bool ok,string message){if(!ok)throw new InvalidDataException(message);}
    static Dictionary<string,object> ReadJson(string file){
        return new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(file));
    }
    static byte[] ReadBundle(string path){
        if(path!=null) return File.ReadAllBytes(path);
        using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("payload")){
            if(stream!=null){
                using(var memory=new MemoryStream()){stream.CopyTo(memory);return memory.ToArray();}
            }
        }
        string legacy=Path.Combine(here,"COS-SYNC.cosupdate");
        Require(File.Exists(legacy),"请从发布页下载新版完整 Setup.exe。");
        return File.ReadAllBytes(legacy);
    }
    static ZipArchive Verified(string path){
        const int size=384;
        if(path!=null){
            long length=new FileInfo(path).Length;
            Require(length>size&&length<=512L*1024*1024,"更新包大小异常。");
        }
        var bytes=ReadBundle(path);
        Require(bytes.LongLength>size&&bytes.LongLength<=512L*1024*1024,"更新包大小异常。");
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
            Require(File.Exists(Path.Combine(target,"release.txt"))&&File.ReadAllText(Path.Combine(target,"release.txt")).Trim()==version,
                    "目标不是 COS-SYNC 的版本目录。");
            Directory.Move(target,stage+"-previous");
        }
        Directory.Move(stage,target);
        return target;
    }
    static void Deploy(string target,string args){
        var info=new ProcessStartInfo(Path.Combine(target,@"runtime\python\python.exe"),@"-B core\deploy.py"+args){
            WorkingDirectory=target, UseShellExecute=false, CreateNoWindow=true,RedirectStandardError=true,StandardErrorEncoding=Encoding.UTF8
        };
        using(var p=Process.Start(info)){
            string error=p.StandardError.ReadToEnd();p.WaitForExit();
            Require(p.ExitCode==0,"无法完成操作。请确认同步已停止，核对安装目录及权限后重试。\n"+error);
        }
    }
    static void Activate(string target){
        using(var probe=Process.Start(new ProcessStartInfo(Path.Combine(target,"COS-SYNC.exe"),"--preflight"){
            WorkingDirectory=target,UseShellExecute=false,CreateNoWindow=true})){
            Require(probe.WaitForExit(20000)&&probe.ExitCode==0,"新客户端预检失败，未切换版本。");
        }
        Deploy(target,"");
    }
    static string Configuration(string home){
        var current=Path.Combine(home,@"Config\desktop.json");
        if(File.Exists(current))return current;
        var old=Path.Combine(home,@"Config\device.json");
        return File.Exists(old)?old:null;
    }
    static void AddCandidate(HashSet<string> candidates,string candidate){
        if(String.IsNullOrWhiteSpace(candidate))return;
        try{
            string full=Path.GetFullPath(Environment.ExpandEnvironmentVariables(candidate.Trim().Trim('"')));
            if(File.Exists(full))full=Path.GetDirectoryName(full);
            for(var dir=new DirectoryInfo(full);dir!=null;dir=dir.Parent){
                if(Configuration(dir.FullName)!=null){
                    CheckHome(dir.FullName);
                    candidates.Add(dir.FullName);
                    break;
                }
            }
        }catch(Exception){}
    }
    static string TaskDirectory(){
        try{
            var ps=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System),@"WindowsPowerShell\v1.0\powershell.exe");
            var command="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $t=Get-ScheduledTask -TaskName 'COSserver Sync' -TaskPath '\\' -ErrorAction SilentlyContinue; if($t){$t.Actions.WorkingDirectory}";
            var encoded=Convert.ToBase64String(Encoding.Unicode.GetBytes(command));
            var info=new ProcessStartInfo(ps,"-NoProfile -NonInteractive -EncodedCommand "+encoded){
                UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,StandardOutputEncoding=Encoding.UTF8};
            using(var proc=Process.Start(info)){
                if(!proc.WaitForExit(5000)){proc.Kill();return null;}
                return proc.ExitCode==0?proc.StandardOutput.ReadToEnd().Trim():null;
            }
        }catch(Exception){return null;}
    }
    static string RegisteredHome(){
        using(var key=Registry.CurrentUser.OpenSubKey(registration)){
            return key==null?null:key.GetValue("InstallLocation") as string;
        }
    }
    static HashSet<string> Detect(){
        var paths=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        AddCandidate(paths,RegisteredHome());
        using(var key=Registry.CurrentUser.OpenSubKey(runKey)){
            var command=key==null?null:key.GetValue("COSserver") as string;
            if(!String.IsNullOrWhiteSpace(command)){
                var match=Regex.Match(command,@"^\s*""([^""]+)""|^\s*(\S+)");
                if(match.Success)AddCandidate(paths,match.Groups[1].Success?match.Groups[1].Value:match.Groups[2].Value);
            }
        }
        AddCandidate(paths,TaskDirectory());
        AddCandidate(paths,@"D:\cos-sync");
        AddCandidate(paths,Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"COS-Sync"));
        return paths;
    }
    static string Choose(){
        var found=Detect();
        if(found.Count==1){
            string home=found.First();
            string old=(string)ReadJson(Configuration(home))["release"];
            bool removed=File.Exists(Path.Combine(home,@"Config\uninstalled.json"));
            if(Ask((removed?"发现已卸载客户端的保留配置 ":"检测到已安装 COS-SYNC ")+old+"\n\n"+home+
                    "\n\n是否在原位置"+(removed?"重新安装":"升级")+"？"))return home;
            return null;
        }
        string suggested=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"COS-Sync");
        if(found.Count==0 && Ask("安装 COS-SYNC 到以下目录？\n\n"+suggested+"\n\n若原版本安装在自定义位置，请选择“否”并浏览原目录。"))return suggested;
        using(var browser=new FolderBrowserDialog{
            Description=found.Count>1?"发现多份配置，请选择要升级的实际安装目录":"选择现有安装目录或新建空目录，不能选择同步数据目录",
            SelectedPath=found.Count>0?found.First():suggested}){
            return browser.ShowDialog()==DialogResult.OK?browser.SelectedPath:null;
        }
    }
    static void CheckHome(string home){
        Require(Path.IsPathRooted(home) && home.Length>3&&!home.StartsWith(@"\\"),"请选择本地非根目录。");
        Normal(home);
        foreach(var part in new[]{"Config","Cache","Logs","Recovery","Releases"}) Normal(Path.Combine(home,part));
        if(!Directory.Exists(home))return;
        Require(Configuration(home)!=null||
            Directory.EnumerateFileSystemEntries(home).All(x=>new[]{"Config","Cache","Logs","Recovery","Releases"}.Contains(Path.GetFileName(x))),
            "新安装请选择空目录，升级请选择包含 Config 的原程序目录。");
    }
    static void RequireClosed(){
        Mutex m;
        if(Mutex.TryOpenExisting(@"Local\COSSyncDesktop3",out m)){
            m.Dispose();
            throw new InvalidOperationException("请等待当前同步完成，并通过托盘退出 COS-SYNC 后重试。");
        }
    }
    static string ValidateInstalled(string home){
        CheckHome(home);
        var file=Path.Combine(home,@"Config\desktop.json");
        Require(File.Exists(file),"未找到已安装的 COS-SYNC 配置。");
        var config=ReadJson(file);
        string v=(string)config["release"];
        Require(Regex.IsMatch(v,@"^[0-9]+\.[0-9]+\.[0-9]+$")&&
            String.Equals(Path.GetFullPath((string)config["home"]),home,StringComparison.OrdinalIgnoreCase),"安装目录和配置不匹配。");
        return v;
    }
    static bool IsRemoved(string home,string version){
        var marker=Path.Combine(home,@"Config\uninstalled.json");
        if(!File.Exists(marker))return false;
        var value=ReadJson(marker);
        var config=ReadJson(Path.Combine(home,@"Config\desktop.json"));
        return (string)value["release"]==version&&(string)value["machine"]==(string)config["machine"]&&
            String.Equals((string)value["home"],home,StringComparison.OrdinalIgnoreCase)&&(bool)config["paused"];
    }
    static void ValidateTree(string path){
        Normal(path);
        foreach(string item in Directory.GetFileSystemEntries(path)){
            var attributes=File.GetAttributes(item);
            Require(!attributes.HasFlag(FileAttributes.ReparsePoint),"程序目录存在链接，请先处理： "+item);
            if(attributes.HasFlag(FileAttributes.Directory))ValidateTree(item);
        }
    }
    static void RemoveLegacyPrograms(string home){
        string oldConfig=Path.Combine(home,@"Config\device.json");
        string oldApp=Path.Combine(home,@"Apps\v2");
        if(!File.Exists(oldConfig)||!Directory.Exists(oldApp))return;
        Dictionary<string,object> info;
        try{info=ReadJson(oldConfig);}catch(Exception){return;}
        if(!info.ContainsKey("release")||!info.ContainsKey("script")||!info.ContainsKey("engine")||
            Convert.ToString(info["release"])!="2.1.0"||Convert.ToString(info["engine"])!="official-bisync")return;
        string script=Path.GetFullPath(Convert.ToString(info["script"]));
        if(!script.StartsWith(oldApp+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))return;
        ValidateTree(oldApp);
        Directory.Delete(oldApp,true);
        string parent=Path.GetDirectoryName(oldApp);
        if(!Directory.EnumerateFileSystemEntries(parent).Any())Directory.Delete(parent);
    }
    static void RemovePrograms(string home,string version){
        string releases=Path.Combine(home,"Releases");
        if(Directory.Exists(releases)){
            Normal(releases);
            var folders=Directory.GetDirectories(releases);
            foreach(string folder in folders){
                string name=Path.GetFileName(folder);
                string release=Path.Combine(folder,"release.txt");
                if(!Regex.IsMatch(name,@"^[0-9]+\.[0-9]+\.[0-9]+$|^stage-[0-9a-f]{32}(-previous)?$")||
                    !File.Exists(release)||!File.Exists(Path.Combine(folder,"COS-SYNC.exe")))continue;
                string content=File.ReadAllText(release).Trim();
                if(!Regex.IsMatch(content,@"^[0-9]+\.[0-9]+\.[0-9]+$")||
                    (!name.StartsWith("stage-")&&name!=content))continue;
                ValidateTree(folder);
                Directory.Delete(folder,true);
            }
            if(!Directory.EnumerateFileSystemEntries(releases).Any())Directory.Delete(releases);
        }
        RemoveLegacyPrograms(home);
        if(String.Equals(RegisteredHome(),home,StringComparison.OrdinalIgnoreCase))
            Registry.CurrentUser.DeleteSubKeyTree(registration,false);
        File.Delete(Path.Combine(home,"COS-Uninstall.exe"));
    }
    static void WaitForExit(int pid){
        try{using(var process=Process.GetProcessById(pid))Require(process.WaitForExit(15000),"请退出客户端或卸载程序后重试。");}
        catch(ArgumentException){}
    }
    static void StartRemove(){
        var home=Path.GetFullPath(here.TrimEnd(Path.DirectorySeparatorChar));
        ValidateInstalled(home);
        RequireClosed();
        if(!Ask("卸载 COS-SYNC？\n\n将移除应用程序、开始菜单、计划任务和自启动项。同步文件、云端文件、配置、历史和恢复副本将保留，以便重新安装。"))return;
        string temporary=Path.Combine(Path.GetTempPath(),"COS-SYNC-Uninstall-"+Guid.NewGuid().ToString("N")+".exe");
        File.Copy(Assembly.GetExecutingAssembly().Location,temporary,false);
        Process.Start(new ProcessStartInfo(temporary,"--remove "+Q(home)+" "+Process.GetCurrentProcess().Id){UseShellExecute=false});
    }
    [STAThread]
    static int Main(string[] args){
        bool verify=args.Length==2&&args[0]=="--verify";
        bool verifyEmbedded=args.Length==1&&args[0]=="--verify-embedded";
        bool extract=args.Length==3&&args[0]=="--test-extract";
        bool update=args.Length==3&&args[0]=="--update";
        bool remove=args.Length==3&&args[0]=="--remove";
        bool uninstall=(args.Length==1&&args[0]=="--uninstall")||(args.Length==0&&String.Equals(Path.GetFileName(Assembly.GetExecutingAssembly().Location),"COS-Uninstall.exe",StringComparison.OrdinalIgnoreCase));
        bool cli=verify||verifyEmbedded||extract;
        string restart=null;
        try{
            // Use the same lock as the previous release.
            bool first;
            using(var mutex=new Mutex(true,@"Local\COSSyncSetup300",out first)){
                if(remove){
                    WaitForExit(int.Parse(args[2]));
                    if(!first){try{Require(mutex.WaitOne(15000),"已有安装程序正在运行。");}catch(AbandonedMutexException){}}
                    RequireClosed();
                    string home=Path.GetFullPath(args[1]);
                    string version=ValidateInstalled(home);
                    if(!IsRemoved(home,version))
                        Deploy(Path.Combine(home,"Releases",version)," --uninstall");
                    Require(IsRemoved(home,version),"卸载配置未完成，程序文件已保留。");
                    RemovePrograms(home,version);
                    MessageBox.Show("卸载成功。同步数据、配置及恢复副本仍保存在原位置。",caption);
                    return 0;
                }
                Require(first,"已有安装或卸载程序正在运行。");
                if(uninstall){StartRemove();return 0;}
                if(update){
                    restart=Path.Combine(here,"COS-SYNC.exe");
                    WaitForExit(int.Parse(args[2]));
                }
                if(verifyEmbedded)Require(Assembly.GetExecutingAssembly().GetManifestResourceNames().Contains("payload"),"安装器缺少嵌入的签名安装内容。");
                using(var zip=Verified((verify||extract||update)?args[1]:null)){
                    string v=ReadVersion(zip);
                    if(verify||verifyEmbedded)return 0;
                    if(extract){Require(!Directory.Exists(args[2]),"测试目录已存在");Extract(zip,args[2],v);return 0;}
                    RequireClosed();
                    string home=update?RootOf(here):Choose();
                    if(home==null)return 0;
                    home=Path.GetFullPath(home);
                    CheckHome(home);
                    string registered=RegisteredHome();
                    Require(String.IsNullOrWhiteSpace(registered)||String.Equals(Path.GetFullPath(registered),home,StringComparison.OrdinalIgnoreCase),
                            "已注册的 COS-SYNC 位于其他目录，请在原安装位置升级。");
                    string active=Configuration(home);
                    if(active!=null&&!File.Exists(Path.Combine(home,@"Config\updating.json"))){
                        var old=ReadJson(active);
                        string oldVersion=(string)old["release"];
                        bool reinstall=Path.GetFileName(active)=="desktop.json"&&IsRemoved(home,oldVersion);
                        Require(new Version(v)>new Version(oldVersion)||(reinstall&&new Version(v)==new Version(oldVersion)),
                                "当前已安装相同或更新的版本。");
                    }
                    if(!Ask("已验证版本 "+v+" 的安装内容。\n\n"+(active==null?"安装到":"在原位置升级或重新安装")+" "+home+
                            "\n\n同步配置、历史和恢复副本将保留。确认继续？"))return 0;
                    var target=Extract(zip,home,v);
                    Activate(target);
                    restart=Path.Combine(target,"COS-SYNC.exe");
                    MessageBox.Show("操作成功。可从开始菜单、本机安装目录或已安装的应用中管理 COS-SYNC。",caption);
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
