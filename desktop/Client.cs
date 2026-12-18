using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using System.Collections;
using System.Collections.Generic;
using Forms = System.Windows.Forms;
using Map = System.Collections.Generic.Dictionary<string,object>;

internal sealed partial class Client {
    readonly Bridge bridge = new Bridge();
    readonly Forms.NotifyIcon tray = new Forms.NotifyIcon();
    readonly DispatcherTimer timer = new DispatcherTimer();
    readonly Window window;
    readonly string root=AppDomain.CurrentDomain.BaseDirectory;
    bool quitting, working, polling, loaded, smoke;
    string ticket="", plan="", notified="", binding="";
    static EventWaitHandle wake;
    static Mutex single;

    [STAThread]
    public static int Main(string[] args) {
        bool test=args.Contains("--smoke"), hidden=args.Contains("--tray");
        if(args.Contains("--preflight")){
            try {
                using(var input=Assembly.GetExecutingAssembly().GetManifestResourceStream("Main.xaml")){
                    var layout=(Window)XamlReader.Load(input);
                    return layout.FindName("Choices")!=null && layout.FindName("Update")!=null?0:1;
                }
            }catch{return 1;}
        }
        var parent=new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory).Parent;
        if(!test && !String.Equals(parent.Name,"Releases",StringComparison.OrdinalIgnoreCase)){
            MessageBox.Show("请使用 COS-Setup.exe 安装或升级，再打开安装目录的 COS-SYNC 快捷方式。","COS-SYNC");return 1;
        }
        string key=@"Local\COSSyncDesktop3"+(test?"Test":"");
        bool first;
        single=new Mutex(true,key,out first);
        wake=new EventWaitHandle(false,EventResetMode.AutoReset,key+"Wake");
        if(!first) {if(!hidden) wake.Set(); return 0;}
        try {
            var app=new Application {ShutdownMode=ShutdownMode.OnExplicitShutdown};
            var client=new Client(test);
            var listener=ThreadPool.RegisterWaitForSingleObject(wake,(o,t)=>app.Dispatcher.BeginInvoke(new Action(client.Show)),null,-1,false);
            app.Startup+=async (s,e)=>await client.Start(hidden);
            app.Exit+=(s,e)=>{listener.Unregister(null);client.tray.Dispose();client.bridge.Dispose();};
            return app.Run();
        } catch(Exception ex) {
            File.AppendAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"startup-error.log"),ex.ToString());
            if(!test && !hidden) MessageBox.Show("客户端无法启动，详情见 startup-error.log。","COS-SYNC");
            return 1;
        } finally { single.ReleaseMutex(); }
    }
    Client(bool test) {
        smoke=test;
        using(var input=Assembly.GetExecutingAssembly().GetManifestResourceStream("Main.xaml"))
            window=(Window)XamlReader.Load(input);
        window.Closing+=(s,e)=>{if(!quitting){e.Cancel=true;window.Hide();}};
        window.StateChanged+=(s,e)=>{if(window.WindowState==WindowState.Minimized)window.Hide();};
        window.AddHandler(Button.ClickEvent,new RoutedEventHandler((s,e)=>{
            var b=e.OriginalSource as Button;
            if(b!=null && b.Tag!=null) Act(b.Tag.ToString());
        }));
        foreach(RadioButton nav in Find<StackPanel>("Nav").Children)
            nav.Checked+=(s,e)=>Navigate(Find<StackPanel>("Nav").Children.IndexOf((RadioButton)s));
        Find<ListView>("History").SelectionChanged+=(s,e)=>{
            var row=Find<ListView>("History").SelectedItem as Row;
            if(row!=null) Find<TextBox>("Detail").Text=row.Error;
        };
        timer.Tick+=async (s,e)=>{if(!working) await Refresh();};
    }
    async Task Start(bool hidden) {
        {
            tray.Icon=System.Drawing.Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
            tray.Text="COS-SYNC · 3.0.0";
            var menu=new Forms.ContextMenuStrip();
            menu.Items.Add("打开客户端",null,(s,e)=>Show());
            menu.Items.Add("立即同步",null,(s,e)=>Act("sync"));
            menu.Items.Add("暂停 / 恢复同步",null,(s,e)=>Act("pause"));
            menu.Items.Add("风险与解锁",null,(s,e)=>{Show();Select(3);});
            menu.Items.Add("运行日志",null,(s,e)=>{Show();Select(4);});
            menu.Items.Add(new Forms.ToolStripSeparator());
            menu.Items.Add("退出客户端（保留计划）",null,(s,e)=>{
                if(working) return;
                quitting=true;timer.Stop();Application.Current.Shutdown();
            });
            tray.ContextMenuStrip=menu;
            tray.DoubleClick+=(s,e)=>Show();
            tray.Visible=true;
            if(!hidden && !smoke) Show();
        }
        await Refresh();
        if(smoke) {
            try {
                Directory.CreateDirectory(Path.Combine(root,"work"));
                if(!loaded) throw new Exception(Find<TextBlock>("Feedback").Text);
                if(!tray.Visible || tray.ContextMenuStrip.Items.Count!=7) throw new Exception("Tray not ready");
                using(var duplicate=System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(
                      Assembly.GetExecutingAssembly().Location, "--tray --smoke"){UseShellExecute=false,CreateNoWindow=true})) {
                    if(!duplicate.WaitForExit(4000) || duplicate.ExitCode!=0) throw new Exception("Single instance failed");
                }
                Find<TextBox>("Log").Text=S(await bridge.Call("logs"),"text");
                for(int i=0;i<7;i++) {
                    Select(i);
                    var body=(FrameworkElement)window.Content;
                    body.Measure(new Size(1040,690));body.Arrange(new Rect(0,0,1040,690));body.UpdateLayout();
                    var bmp=new RenderTargetBitmap(1040,690,96,96,PixelFormats.Pbgra32);
                    bmp.Render(body);
                    var enc=new PngBitmapEncoder();enc.Frames.Add(BitmapFrame.Create(bmp));
                    using(var f=File.Create(Path.Combine(root,"work","page"+i+".png"))) enc.Save(f);
                }
                Application.Current.Shutdown(0);
            } catch(Exception ex){File.WriteAllText(Path.Combine(root,"work","smoke-fail.txt"),ex.ToString());Application.Current.Shutdown(1);}
        } else timer.Start();
    }
    T Find<T>(string name) where T:class {return (T)window.FindName(name);}
    void Show(){window.Show();window.WindowState=WindowState.Normal;window.Activate();timer.Interval=TimeSpan.FromSeconds(1);}
    void Select(int i){((RadioButton)Find<StackPanel>("Nav").Children[i]).IsChecked=true;}
    void Navigate(int i) {
        var pages=Find<Grid>("Pages");
        for(int n=0;n<pages.Children.Count;n++) pages.Children[n].Visibility=n==i?Visibility.Visible:Visibility.Collapsed;
        Text("Heading",((RadioButton)Find<StackPanel>("Nav").Children[i]).Content.ToString());
        if(i==4 && !smoke) Act("logs");
    }
    void Note(string msg,bool error=false) {
        Text("Feedback",msg);
        var label=Find<TextBlock>("Feedback");
        label.ToolTip=msg;label.Foreground=error?Brushes.Firebrick:Brushes.SteelBlue;
        if(!smoke && error) tray.Text="COS-SYNC · 请查看运行日志";
    }
    bool Confirm(string msg){return MessageBox.Show(window,msg,"COS-SYNC · 确认操作",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)==MessageBoxResult.Yes;}
    int Number(string name){return int.Parse(Find<TextBox>(name).Text);}
    bool Check(string name){return Find<CheckBox>(name).IsChecked==true;}
    string Input(string name){return Find<TextBox>(name).Text.Trim();}
    async void Act(string action) {
        if(working) return;
        working=true;
        try {
            object data=null;
            switch(action) {
            case "logsPage": working=false; Select(4); return;
            case "risks":Select(3);return;
            case "pick":
                using(var d=new Forms.FolderBrowserDialog()){
                    d.Description="选择本地同步目录";
                    if(d.ShowDialog()==Forms.DialogResult.OK) Find<TextBox>("Local").Text=d.SelectedPath;
                }return;
            case "schedule":data=new {interval_minutes=Number("Interval"),schedule_enabled=Check("Periodic"),sync_on_login=Check("Login")};break;
            case "startup":data=new {enabled=Check("Startup")};break;
            case "advanced":data=new {recovery_days=Number("Days"),recovery_mib=Number("Capacity"),bandwidth_mib=double.Parse(Input("Bandwidth"))};break;
            case "local":
                if(!Confirm("保存同步目录 "+Input("Local")+"？\n切换真实目录将使用单独的同步历史。"))return;
                data=new {local=Input("Local"),confirmed=true};break;
            case "test":case "cloud":
                if(action=="cloud"&&!Confirm("连接到 "+Input("Bucket")+"/"+Input("Prefix")+"？\n核对已保存的同步目录后再恢复同步。"))return;
                data=new {bucket=Input("Bucket"),prefix=Input("Prefix"),region=Input("Region"),access_id=Find<PasswordBox>("Id").Password,secret=Find<PasswordBox>("Secret").Password,confirmed=true};break;
            case "unlock":
                if(ticket==""||!Confirm("确定所有设备均已停止同步，并已暂停各端计划？\n解锁仍在运行的任务可能造成数据损坏。"))return;
                data=new {confirmed=true,ticket=ticket}; break;
            case "later":Select(0);Note("未执行合并。可随时在风险与解锁页选择方向。");return;
            case "review":case "preferLocal":case "preferCloud":
                string preference=action=="preferLocal"?"local":action=="preferCloud"?"cloud":"";
                string message=preference=="local"?"以本地为最新，覆盖冲突的云端版本。":preference=="cloud"?"以云端为最新，覆盖冲突的本地版本。":"允许本次变更。";
                string reviewed=plan;
                if(reviewed==""||!Confirm(Find<TextBlock>("Risk").Text+"\n\n"+message+"\n确认已核对清单并开始同步？"))return;
                action="sync";data=new {plan=reviewed,preference=preference};break;
            case "update":
                using(var choose=new Forms.OpenFileDialog{Filter="COS-SYNC 更新包|*.cosupdate",Title="选择签名更新包"}) {
                    if(choose.ShowDialog()!=Forms.DialogResult.OK)return;
                    if(!Confirm("将退出客户端并启动更新助手，系统会先校验所选文件。继续？"))return;
                    var info=new System.Diagnostics.ProcessStartInfo(Path.Combine(root,"COS-Setup.exe"),
                        "--update \""+choose.FileName+"\" "+System.Diagnostics.Process.GetCurrentProcess().Id);
                    info.WorkingDirectory=root;
                    System.Diagnostics.Process.Start(info);
                    quitting=true;timer.Stop();Application.Current.Shutdown();
                }return;
            case "logs":case "errors":
                var log=S(await bridge.Call("logs"),"text");
                if(action=="errors")log=String.Join("\n",log.Split('\n').Where(x=>new[]{"error","blocked","critical","失败","异常","拒绝","无法","Error"}.Any(k=>x.IndexOf(k,StringComparison.OrdinalIgnoreCase)>=0)));
                var box=Find<TextBox>("Log");box.Text=log.Trim()==""?"暂无错误。":log;box.ScrollToEnd();return;
            case "root":case "localFolder":case "mock":case "logFolder":case "recovery":
                data=new {kind=action=="logFolder"?"logs":action=="localFolder"?"local":action};action="open";break;
            }
            Note("正在处理…");
            var result=await bridge.Call(action,data);
            if(action=="cloud"){Find<PasswordBox>("Id").Clear();Find<PasswordBox>("Secret").Clear();}
            if(action=="lock"||action=="unlock"){
                ticket=S(result,"ticket");Find<Button>("Unlock").IsEnabled=ticket!="";
                Text("LockInfo",S(result,"message"));
            }
            Note(S(result,"message"));
            await Refresh();
        } catch(Exception ex) {
            Note(ex is FormatException?"请检查数字格式。":ex.Message,true);
            if(action=="unlock"||action=="lock"){ticket="";Find<Button>("Unlock").IsEnabled=false;Text("LockInfo",ex.Message);}
        } finally {working=false;}
    }
}
