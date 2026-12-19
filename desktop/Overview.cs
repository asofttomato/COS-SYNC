using System;
using System.Linq;
using System.IO;
using System.Collections;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using Map = System.Collections.Generic.Dictionary<string,object>;

internal sealed partial class Client {
    static string S(Map m,string key){object v;return m.TryGetValue(key,out v)?Convert.ToString(v):"";}
    static double N(Map m,string key){object v;return m.TryGetValue(key,out v)?Convert.ToDouble(v):0;}
    static bool B(Map m,string key){return S(m,key)=="True";}
    static string SizeOf(double n) {
        int i=0;while(n>=1024&&i<4){n/=1024;i++;}
        return n.ToString("0.#")+" "+new[]{"B","KiB","MiB","GiB","TiB"}[i];
    }
    static string Clock(double n){return new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc).AddSeconds(n).ToLocalTime().ToString("MM-dd HH:mm:ss");}
    static string ResultName(string s){
        switch(s){
            case "busy":return "锁被占用";
            case "synchronized":return "同步完成";
            case "running":return "执行中";
            case "blocked":return "风险拦截";
            case "error":return "任务失败";
            case "connection":return "连接成功";
            default:return "等待首次同步";
        }
    }
    class Row {
        public string Time{get;set;} public string Result{get;set;} public string Size{get;set;}
        public string Requests{get;set;} public string Checks{get;set;} public string Duration{get;set;} public string Error{get;set;}
    }
    void Text(string id,string s){Find<TextBlock>(id).Text=s;}
    void Populate(Map c,Map cloud) {
        Find<CheckBox>("Periodic").IsChecked=B(c,"schedule_enabled");
        Find<CheckBox>("Login").IsChecked=B(c,"sync_on_login");
        Find<CheckBox>("Startup").IsChecked=B(c,"app_autostart");
        Find<TextBox>("Local").Text=S(c,"sync_local");
        Find<CheckBox>("SharedNtfs").IsChecked=B(c,"shared_ntfs");
        foreach(var id in new[]{"Bucket","Region","Prefix"}) Find<TextBox>(id).Text=S(cloud,id.ToLowerInvariant());
        Find<TextBox>("Interval").Text=S(c,"interval_minutes");
        Find<TextBox>("Days").Text=S(c,"recovery_days");Find<TextBox>("Capacity").Text=S(c,"recovery_mib");Find<TextBox>("Bandwidth").Text=S(c,"bandwidth_mib");
    }
    string historyKey="";
    void Usage(Map usage,bool running){
        var history=((IEnumerable)usage["history"]).Cast<Map>().ToArray();
        var totals=(Map)usage["totals"];
        var key=String.Join("",history.Select(r=>S(r,"id")+S(r,"outcome")))+running+DateTime.Today;
        if(key==historyKey)return;
        historyKey=key;
        var rows=history.Select(r=>new Row{Time=Clock(N(r,"started")),Result=S(r,"outcome")=="running"&&!running?"中断":ResultName(S(r,"outcome")),
            Size=SizeOf(N(r,"bytes")),Checks=S(r,"checks"),Requests=S(r,"requests"),Duration=N(r,"duration").ToString("0.0")+" 秒",
            Error=S(r,"error")==""?"本次任务无错误记录。":S(r,"error")}).ToArray();
        Find<ListView>("History").ItemsSource=rows;
        Text("Recent",rows.Length==0?"暂无记录":String.Join("\n",rows.Take(3).Select(r=>r.Time+"       "+r.Result+"       "+r.Size)));
        Text("Totals","今日任务 "+S((Map)usage["today"],"runs")+" 次     记录期内共 "+SizeOf(N(totals,"bytes"))+"     COS 请求 "+S(totals,"requests")+" 次");
        var chart=Find<UniformGrid>("Chart");chart.Children.Clear();
        var days=((IEnumerable)usage["daily"]).Cast<Map>().ToArray();
        double top=Math.Max(1,days.Max(x=>N(x,"bytes")));
        foreach(var d in days) {
            double n=N(d,"bytes");
            var col=new StackPanel {VerticalAlignment=VerticalAlignment.Bottom,ToolTip=S(d,"requests")+" 次请求"};
            col.Children.Add(new TextBlock{Text=SizeOf(n),HorizontalAlignment=HorizontalAlignment.Center,FontSize=12});
            col.Children.Add(new Border{Background=Brushes.RoyalBlue,CornerRadius=new CornerRadius(4),Width=30,Height=Math.Max(3,n*90/top),Margin=new Thickness(0,6,0,6)});
            col.Children.Add(new TextBlock{Text=S(d,"day").Substring(5),HorizontalAlignment=HorizontalAlignment.Center,FontSize=12});
            chart.Children.Add(col);
        }
    }
    async Task Refresh() {
        if(polling)return;
        polling=true;
        try {
            var data=await bridge.Call("state");
            var c=(Map)data["config"];var cloud=(Map)c["cloud"];var progress=(Map)data["progress"];
            var last=(Map)data["last"];var service=(Map)data["service"];var alert=(Map)data["alert"];
            bool running=B(progress,"running"),demo=B(c,"demo"),paused=B(c,"paused");
            if(!loaded){Populate(c,cloud);loaded=true;}
            if(binding!=S(c,"binding")){
                binding=S(c,"binding");ticket="";Find<Button>("Unlock").IsEnabled=false;
                Text("LockInfo","尚未查询");
            }
            if(S(last,"binding")!=binding) last=new Map();
            if(S(alert,"binding")!=binding) alert=new Map();
            var m=running?progress:last;
            string outcome=S(last,"outcome"),state=running?"正在同步":paused?"已暂停":ResultName(outcome);
            Text("CurrentVersion","COS-SYNC  "+S(c,"release"));
            Text("SideVersion","Windows   /   "+S(c,"release"));
            window.Title="COS-SYNC  ·  "+S(c,"release");
            Text("Mode",demo?"●  离线沙盒":"●  腾讯云 COS");
            Text("State",state);
            if(!smoke) tray.Text="COS-SYNC · "+state;
            Find<TextBlock>("State").Foreground=paused||outcome=="blocked"||outcome=="error"?Brushes.Sienna:Brushes.Teal;
            Find<Button>("Sync").IsEnabled=!running&&!paused;
            Find<Button>("Pause").IsEnabled=!running;
            Find<Button>("Pause").Content=paused?"恢复同步":"暂停同步";
            Find<Button>("Mock").Visibility=demo?Visibility.Visible:Visibility.Collapsed;
            var bar=Find<ProgressBar>("Progress");bar.IsIndeterminate=running;bar.Visibility=running?Visibility.Visible:Visibility.Collapsed;
            Text("Last",!demo&&!B(c,"has_credentials")?"请先在同步设置中保存目录和云端连接。":running?"当前速度  "+SizeOf(N(m,"speed"))+"/s":(last.Count==0?"点击立即同步，首次将合并两端文件。":"上次结束  "+S(last,"completed")+"  "+S(last,"error")));
            Text("Bytes",SizeOf(N(m,"bytes")));Text("Checks",N(m,"checks")+" / "+N(m,"transfers"));Text("Requests",N(m,"requests").ToString());
            Text("Elapsed",N(m,"duration").ToString("0.0")+" 秒");
            Text("Schedule",(paused?"手动与计划均已暂停":B(c,"schedule_enabled")?"每 "+S(c,"interval_minutes")+" 分钟    下次预计 "+Clock(N(service,"next")):"定时同步已关闭")+"      登录同步"+(B(c,"sync_on_login")?"已开启":"已关闭"));
            Text("Paths","本地     "+S(c,"local")+"\n云端     "+(demo?Path.Combine(root,@"Sandbox\Cloud"):S(cloud,"bucket")+"/"+S(cloud,"prefix")));
            Text("Memory","核心内存 "+SizeOf(N(service,"memory"))+"    运行 "+(int)(N(service,"uptime")/60)+" 分钟");
            Text("Credentials","凭据"+S(c,"credential_hint")+"，留空沿用已保存的值。");
            Usage((Map)data["usage"],running);
            Text("Risk",alert.Count==0?"当前没有待处理的高风险操作。":S(alert,"message"));
            var files=Find<TextBox>("Files");
            if(files.Text!=S(alert,"details")) files.Text=S(alert,"details");
            plan=S(alert,"plan");
            bool choose=B(alert,"choice"),canReview=plan!=""&&!running&&!paused;
            Find<WrapPanel>("Choices").Visibility=choose?Visibility.Visible:Visibility.Collapsed;
            Find<WrapPanel>("Choices").IsEnabled=canReview;
            Find<Button>("Review").Visibility=choose?Visibility.Collapsed:Visibility.Visible;
            Find<Button>("Review").IsEnabled=canReview;
            Find<Button>("Update").IsEnabled=!running;
            timer.Interval=TimeSpan.FromSeconds(running?1:window.IsVisible?3:6);
            if(alert.Count==0)notified="";
            if(!smoke&&!running&&alert.Count>0&&!B(alert,"seen")&&notified!=S(alert,"id")){
                notified=S(alert,"id");Show();Select(3);
                MessageBox.Show(window,S(alert,"message")+"\n\n已拦截本次操作，请在风险与解锁页核对。","COS-SYNC · 高风险",MessageBoxButton.OK,MessageBoxImage.Warning);
                await bridge.Call("seen",new {id=notified});
            }
        } catch(Exception ex){timer.Interval=TimeSpan.FromSeconds(5);Note(ex.Message,true);}
        finally {polling=false;}
    }
}
