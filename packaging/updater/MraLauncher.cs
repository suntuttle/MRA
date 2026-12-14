using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using System.Collections.Generic;

// Only dispatches the official CLI. Download/install/trust/rollback belong to UniversalUpdater.
class MraLauncher {
 static string Folder=Path.GetDirectoryName(System.Reflection.Assembly.GetExecutingAssembly().Location);
 static string Product=Path.GetFullPath(Path.Combine(Folder,".."));
 static string AppDir=Path.Combine(Product,"App");
 static string Config=Path.Combine(Folder,"updater.config.json");
 static string Exe=Path.Combine(Folder,"universal-updater.exe");
 static string Quote(string x){return "\""+x.Replace("\"", "\\\"")+"\"";}
 static string PipeName(){using(var h=SHA256.Create()){return "MRA-"+BitConverter.ToString(h.ComputeHash(Encoding.UTF8.GetBytes(AppDir.TrimEnd('\\').ToLowerInvariant()))).Replace("-","").ToLowerInvariant().Substring(0,24);}}
 static bool Send(string command){try{using(var p=new NamedPipeClientStream(".",PipeName(),PipeDirection.InOut)){p.Connect(500);p.ReadMode=PipeTransmissionMode.Message;byte[] b=Encoding.UTF8.GetBytes(command);p.Write(b,0,b.Length);p.Flush();byte[] reply=new byte[64];int count=p.Read(reply,0,reply.Length);return Encoding.UTF8.GetString(reply,0,count)=="accepted";}}catch(IOException){return false;}catch(TimeoutException){return false;}}
 static int Cli(string command,string config,out string output){
  var info=new ProcessStartInfo(Exe,command+" --config "+Quote(config));info.UseShellExecute=false;info.CreateNoWindow=true;info.RedirectStandardOutput=true;info.RedirectStandardError=true;info.WorkingDirectory=Folder;
  using(var p=Process.Start(info)){Task<string> o=p.StandardOutput.ReadToEndAsync(),e=p.StandardError.ReadToEndAsync();p.WaitForExit();Task.WaitAll(o,e);output=o.Result+e.Result;return p.ExitCode;}
 }
 static void Record(string text){try{string d=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"MorningRoutineAutomation","logs");Directory.CreateDirectory(d);File.AppendAllText(Path.Combine(d,"updater-launcher.log"),DateTime.Now.ToString("s")+" "+text+Environment.NewLine,Encoding.UTF8);}catch(Exception){}}
 static int Run(string config){string output;int code=Cli("run",config,out output);if(code!=0){Record(output);MessageBox.Show("MRA를 실행하지 못했습니다. 이미 실행 중이거나 업데이트 중일 수 있습니다.\n\n"+output,"MRA 실행 확인");}return code;}
 [STAThread]static int Main(string[] args){try{
  Application.EnableVisualStyles();string mode="run";
  for(int i=0;i<args.Length;i++){
   if(args[i]=="--wait-pid") {int pid=int.Parse(args[++i]);try{using(var p=Process.GetProcessById(pid)){if(!p.WaitForExit(120000))throw new Exception("MRA가 종료되지 않았습니다. 진행 중인 작업을 완료한 뒤 다시 시도하세요.");}}catch(ArgumentException){}}
   else if(args[i]=="--scheduled")mode="scheduled";
   else if(args[i]=="--check-update")mode="check";
   else if(args[i]=="--update")mode="update";
   else if(args[i]=="--rollback")mode="rollback";
   else if(args[i]=="--docs")mode="docs";
   else if(args[i]=="--self-update")mode="self-update";
   else throw new Exception("지원하지 않는 실행 옵션입니다.");
  }
  if(!File.Exists(Exe)||!File.Exists(Config))throw new Exception("Updater와 App 폴더 전체를 함께 압축 해제하세요.");
  if(mode=="run"||mode=="scheduled"){
   if(Send(mode=="scheduled"?"scheduled":"activate"))return 0;
   return Run(mode=="scheduled"?Path.Combine(Folder,"updater.scheduled.config.json"):Config);
  }
  string output;int code;
  if(mode=="check"){
   code=Cli("check",Config,out output);Record(output);
   if(code!=0){MessageBox.Show("업데이트 확인에 실패했습니다. 서명·네트워크·로그를 확인하세요. 기존 설치본을 실행합니다.\n\n"+output,"MRA 업데이트 확인 실패");Run(Config);return code;}
   var parsed=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(output.Trim());
   string version=Convert.ToString(parsed["version"]);
   if(MessageBox.Show("확인된 서명 릴리스: "+version+"\n업데이트를 적용하고 MRA를 다시 실행할까요?","MRA 업데이트",MessageBoxButtons.YesNo,MessageBoxIcon.Information)!=DialogResult.Yes)return Run(Config);
   mode="update";
  }
  string cmd=mode=="update"?"update --restart":mode=="docs"?"update --component docs":mode;
  code=Cli(cmd,Config,out output);Record(output);
  if(code!=0){MessageBox.Show("업데이트 작업이 실패했습니다. 성공으로 처리하지 않았습니다.\n\n"+output+"\n기존 설치본을 실행합니다.","MRA 업데이트 실패");if(mode!="self-update")Run(Config);return code;}
  if(mode=="rollback"||mode=="docs")MessageBox.Show(output,"MRA 업데이트 결과");
  return code;
 }catch(Exception error){Record(error.GetType().Name+": "+error.Message);MessageBox.Show(error.Message,"MRA 실행·업데이트 확인",MessageBoxButtons.OK,MessageBoxIcon.Warning);return 1;}}
}
