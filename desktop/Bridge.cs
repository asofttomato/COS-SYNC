using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Map = System.Collections.Generic.Dictionary<string,object>;

internal sealed class Bridge : IDisposable {
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength=32*1024*1024 };
    readonly SemaphoreSlim gate = new SemaphoreSlim(1,1);
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    Process proc;
    void Start() {
        var info = new ProcessStartInfo(Path.Combine(root,@"runtime\python\python.exe"), @"-u core\bridge.py") {
            WorkingDirectory=root, CreateNoWindow=true, UseShellExecute=false,
            RedirectStandardInput=true, RedirectStandardOutput=true, RedirectStandardError=true
        };
        proc = new Process { StartInfo=info };
        proc.ErrorDataReceived += (s,e) => {
            if (e.Data!=null) try { File.AppendAllText(Path.Combine(root,@"..\..\Logs\desktop.log"),e.Data+Environment.NewLine); } catch(IOException) {}
        };
        proc.Start();
        proc.BeginErrorReadLine();
    }
    public async Task<Map> Call(string action, object data=null) {
        await gate.WaitAsync();
        try {
            if (proc==null || proc.HasExited) Start();
            var bytes=Encoding.UTF8.GetBytes(json.Serialize(new {action,data})+"\n");
            var stream=proc.StandardInput.BaseStream;
            await stream.WriteAsync(bytes,0,bytes.Length);
            await stream.FlushAsync();
            var line=await proc.StandardOutput.ReadLineAsync();
            if (line==null) throw new IOException("本机核心已退出，请查看 data\\Logs\\desktop.log。");
            var result=json.Deserialize<Map>(line);
            if(result.ContainsKey("error")) throw new IOException((string)result["error"]);
            return result;
        } finally {gate.Release();}
    }
    public void Dispose() {
        if(proc!=null) { if(!proc.HasExited) proc.StandardInput.Close(); proc.Dispose(); }
    }
}

