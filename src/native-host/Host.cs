using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Collections.Generic;
using System.Threading;
using System.Web.Script.Serialization;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

internal static class Host {
    static JavaScriptSerializer Serializer() { return new JavaScriptSerializer { MaxJsonLength=16384, RecursionLimit=8 }; }
    static readonly Regex Token = new Regex("^[a-f0-9]{32}$");
    static readonly Regex Build = new Regex("^[A-Za-z0-9._-]{1,128}$");
    static readonly Regex Id = new Regex("^[a-p]{32}$");
    static readonly string Home = AppDomain.CurrentDomain.BaseDirectory;
    static readonly Stream In = Console.OpenStandardInput(), Out = Console.OpenStandardOutput();
    static volatile bool disconnected = false;
    [StructLayout(LayoutKind.Sequential)]
    struct FileInfoNative {
        public uint attributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME creation,access,write;
        public uint volume,sizeHigh,sizeLow,links,indexHigh,indexLow;
    }
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle handle,out FileInfoNative info);

    // Conservative preflight, not a race-free same-user security boundary.
    static void ValidateDirectory(string directory) {
        string full=directory.TrimEnd(Path.DirectorySeparatorChar);
        if(!Regex.IsMatch(full,@"^[A-Za-z]:\\"))throw new InvalidDataException("Local drive path required");
        var current=new DirectoryInfo(full);
        while(current!=null) {
            if(!current.Exists||(current.Attributes&FileAttributes.ReparsePoint)!=0)
                throw new InvalidDataException("Redirected or missing directory");
            current=current.Parent;
        }
    }
    static void VerifyFileHandle(FileStream stream) {
        FileInfoNative info;
        if(!GetFileInformationByHandle(stream.SafeFileHandle,out info)||info.links!=1||
           (info.attributes&(uint)(FileAttributes.Directory|FileAttributes.ReparsePoint))!=0)
            throw new InvalidDataException("Unsafe file identity");
    }
    static void PreflightFile(string path) {
        ValidateDirectory(Path.GetDirectoryName(path));
        FileAttributes attributes;
        try{attributes=File.GetAttributes(path);}
        catch(FileNotFoundException){return;}
        if((attributes&(FileAttributes.Directory|FileAttributes.ReparsePoint))!=0)
            throw new InvalidDataException("Unsafe file type");
        using(var f=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
            VerifyFileHandle(f);
    }
    static string ReadLocal(string name) {
        string path=Path.Combine(Home,name);
        PreflightFile(path);
        using(var f=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete)) {
            VerifyFileHandle(f);
            if(f.Length>16384)throw new InvalidDataException("Oversized mailbox file");
            using(var reader=new StreamReader(f,new UTF8Encoding(false,true)))return reader.ReadToEnd();
        }
    }
    static string Field(Dictionary<string,object> x, string k) {
        object v; return x.TryGetValue(k,out v) ? v as string : null;
    }
    static Dictionary<string,object> Parse(string s) { return Serializer().Deserialize<Dictionary<string,object>>(s); }
    static long Now() { return (long)(DateTime.UtcNow-new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc)).TotalSeconds; }
    static byte[] Exact(int n) {
        byte[] b=new byte[n]; int p=0;
        while(p<n){int r=In.Read(b,p,n-p);if(r==0)throw new EndOfStreamException();p+=r;}
        return b;
    }
    static Dictionary<string,object> Read() {
        int n=BitConverter.ToInt32(Exact(4),0);
        if(n<2||n>16384)throw new InvalidDataException("Invalid native message");
        return Parse(new UTF8Encoding(false,true).GetString(Exact(n)));
    }
    static void Write(object x) {
        byte[] b=Encoding.UTF8.GetBytes(Serializer().Serialize(x));
        Out.Write(BitConverter.GetBytes(b.Length),0,4);Out.Write(b,0,b.Length);Out.Flush();
    }
    static void Atomic(string name,object x) {
        string path=Path.Combine(Home,name), tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        PreflightFile(path);
        try {
            using(var file=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
            using(var writer=new StreamWriter(file,new UTF8Encoding(false))) {
                VerifyFileHandle(file);
                writer.Write(Serializer().Serialize(x));
                writer.Flush();
                file.Flush(true);
            }
            for(int i=0;;i++) {
                try { PreflightFile(path);if(File.Exists(path))File.Replace(tmp,path,null);else File.Move(tmp,path);return; }
                catch(IOException){if(i>=8)throw;Thread.Sleep(25);}
            }
        } finally { if(File.Exists(tmp))File.Delete(tmp); }
    }
    static bool ValidApplication(Dictionary<string,object> req,string boot,string build,long now) {
        object expiry; string nonce=Field(req,"nonce"),tx=Field(req,"transaction_id"),op=Field(req,"operation");
        if(req.Count!=6||(op!="prepare"&&op!="resume"&&op!="activate"&&op!="health")||nonce==null||!Token.IsMatch(nonce)||tx==null||!Token.IsMatch(tx)||
           Field(req,"boot")!=boot||Field(req,"build")!=build||!req.TryGetValue("expires",out expiry)||(!(expiry is int)&&!(expiry is long)))return false;
        long end=Convert.ToInt64(expiry);return end>now&&end<=now+120;
    }
    static int Main(string[] args) {
        try {
            ValidateDirectory(Home);
            var cfg=Parse(ReadLocal("config.json"));
            string id=Field(cfg,"extension_id");
            if(id==null||!Id.IsMatch(id)||args.Length<1||args[0]!="chrome-extension://"+id+"/")return 2;
            // A host is enrolled for precisely one deployment. Multiple simultaneous
            // workers cannot acquire the same channel.
            string lockPath=Path.Combine(Home,"connected.lock");
            PreflightFile(lockPath);
            using(var lease=new FileStream(lockPath,FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None)) {
                VerifyFileHandle(lease);
                PreflightFile(Path.Combine(Home,"retiring.json"));
                if(File.Exists(Path.Combine(Home,"retiring.json")))return 4;
                var hello=Read();
                string boot=Field(hello,"boot"),build=Field(hello,"build"),ack=Field(hello,"ack");
                if(hello.Count!=4||Field(hello,"type")!="hello"||boot==null||!Token.IsMatch(boot)||build==null||!Build.IsMatch(build)||ack==null||(ack!=""&&!Token.IsMatch(ack)))return 3;
                // Legacy wrappers send no further frames. Cooperating wrappers
                // may return bounded application preparation/resume evidence.
                int migrationCapabilities=0;
                var reader=new Thread(delegate(){
                    try {
                        while(!disconnected) {
                            var reply=Read();
                            object canActivate,canHealth,canResume;
                            if((reply.Count==5||reply.Count==6)&&Field(reply,"type")=="migration-capabilities"&&Field(reply,"boot")==boot&&Field(reply,"build")==build&&
                               reply.TryGetValue("activate",out canActivate)&&canActivate is bool&&reply.TryGetValue("health",out canHealth)&&canHealth is bool) {
                                if(reply.Count==6&&(!reply.TryGetValue("resume",out canResume)||!(canResume is bool)))continue;
                                bool resume=reply.TryGetValue("resume",out canResume)&&canResume is bool&&(bool)canResume;
                                Interlocked.Exchange(ref migrationCapabilities,1+((bool)canActivate?2:0)+((bool)canHealth?4:0)+(resume?8:0));
                                continue;
                            }
                            if(!File.Exists(Path.Combine(Home,"application-request.json")))continue;
                            var req=Parse(ReadLocal("application-request.json"));
                            string operation=Field(req,"operation"),nonce=Field(req,"nonce"),tx=Field(req,"transaction_id"),outcome=Field(reply,"outcome");
                            if(reply.Count!=7||Field(reply,"type")!="application-result"||Field(reply,"operation")!=operation||
                               Field(reply,"nonce")!=nonce||Field(reply,"transaction_id")!=tx||Field(reply,"boot")!=boot||Field(reply,"build")!=build||
                               (outcome!="prepared"&&outcome!="resumed"&&outcome!="healthy"&&outcome!="unsupported"&&outcome!="failed")||
                               !ValidApplication(req,boot,build,Now()))continue;
                            if((outcome=="prepared"&&operation!="prepare")||(outcome=="resumed"&&operation!="resume")||(outcome=="healthy"&&operation!="health")||operation=="activate")continue;
                            Atomic("application-receipt.json",new {extension_id=id,operation=operation,nonce=nonce,transaction_id=tx,boot=boot,build=build,outcome=outcome,seen=Now()});
                        }
                    }catch{}finally{disconnected=true;}
                });
                reader.IsBackground=true;reader.Start();
                Write(new {type="migration-capabilities",boot=boot,build=build});
                string delivered="",applicationDelivered="";
                long last=0;
                while(!disconnected) {
                    long now=Now();
                    if(now!=last) {
                        int cap=Interlocked.CompareExchange(ref migrationCapabilities,0,0);
                        Atomic("status.json",new {extension_id=id,boot=boot,build=build,ack=ack,seen=now,pid=Process.GetCurrentProcess().Id,application_protocol=1,migration_protocol=cap&1,migration_activate=(cap&2)!=0,migration_health=(cap&4)!=0,migration_resume=(cap&8)!=0});
                        last=now;
                    }
                    string path=Path.Combine(Home,"request.json");
                    string retiring=Path.Combine(Home,"retiring.json");
                    // Retirement refuses a connected host rather than killing it.
                    // While admission is blocked, keep the lease/heartbeat but
                    // do not deliver new requests.
                    if(!File.Exists(retiring)&&File.Exists(path)&&!File.Exists(Path.Combine(Home,"application-request.json"))) {
                        try {
                            var req=Parse(ReadLocal("request.json"));
                            string nonce=Field(req,"nonce"),target=Field(req,"boot"),want=Field(req,"build");
                            object expires;
                            if(req.Count==5&&Field(req,"type")=="reload"&&nonce!=null&&Token.IsMatch(nonce)&&nonce!=delivered&&target==boot&&want!=null&&Build.IsMatch(want)&&req.TryGetValue("expires",out expires)) {
                                if(!(expires is int)&&!(expires is long))throw new FormatException("Integer expiry required");
                                long expiry=Convert.ToInt64(expires);
                                long dispatchNow=Now();
                                if(expiry>=dispatchNow&&expiry<=dispatchNow+120&&!File.Exists(retiring)&&!File.Exists(Path.Combine(Home,"application-request.json"))) {
                                    delivered=nonce;
                                    Write(new {type="reload",nonce=nonce,boot=boot,build=want});
                                }
                            }
                        } catch(IOException) {} catch(ArgumentException) {} catch(FormatException) {} catch(OverflowException) {}
                    }
                    if(!File.Exists(retiring)&&File.Exists(Path.Combine(Home,"application-request.json"))&&!File.Exists(path)) {
                        try {
                            var req=Parse(ReadLocal("application-request.json"));
                            string nonce=Field(req,"nonce");
                            if(nonce!=applicationDelivered&&ValidApplication(req,boot,build,Now())&&!File.Exists(retiring)) {
                                applicationDelivered=nonce;
                                Write(new {type="application",operation=Field(req,"operation"),nonce=nonce,transaction_id=Field(req,"transaction_id"),boot=boot,build=build,expires=req["expires"]});
                            }
                        }catch(IOException){}catch(ArgumentException){}catch(FormatException){}catch(OverflowException){}
                    }
                    Thread.Sleep(250);
                }
            }
            return 0;
        } catch(Exception e) {
            // stderr only; stdout is exclusively framed native messaging.
            Console.Error.WriteLine(e.GetType().Name);
            return 1;
        }
    }
}
