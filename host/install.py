"""Build a pinned decoder and install a per-user macOS Outlook reader."""
import argparse,io,os,plistlib,secrets,shutil,subprocess,sys,tarfile,tempfile
from pathlib import Path
PIN='e113e83cfd7b9779581f53e642c996f10b6bb4a5'
def main():
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--source',type=Path,required=True,help='Local outlookcache Git checkout');parser.add_argument('--dry-run',action='store_true');args=parser.parse_args()
 if sys.platform!='darwin':parser.error('The Outlook cache reader requires macOS.')
 source=args.source.resolve();head=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
 if head!=PIN:raise SystemExit('Checkout must be at pinned commit '+PIN)
 if not shutil.which('go'):raise SystemExit('Install the Go version required by the pinned go.mod first.')
 private=Path.home()/'.local/share/federal-crm/outlook';root=Path(__file__).resolve().parent
 if args.dry_run:print('Pinned source verified; would install a read only reader at '+str(private));return
 private.mkdir(parents=True,exist_ok=True);private.chmod(0o700)
 # Build only committed source, never untracked additions in the checkout.
 archive=subprocess.check_output(['git','-C',str(source),'archive',PIN])
 with tempfile.TemporaryDirectory() as temp:
  with tarfile.open(fileobj=io.BytesIO(archive)) as tar:tar.extractall(temp,filter='data')
  subprocess.run(['go','build','-trimpath','-o',str(private/'outlookcache'),'./cmd/outlookcache'],cwd=temp,check=True)
  shutil.copy2(Path(temp)/'LICENSE',private/'LICENSE.outlookcache')
 shutil.copy2(root/'host_outlook.py',private/'host_outlook.py')
 key=private/'reader-key'
 if not key.exists():key.write_text(secrets.token_urlsafe(48))
 key.chmod(0o600)
 venv=private/'venv'
 if not venv.exists():subprocess.run([sys.executable,'-m','venv',str(venv)],check=True)
 subprocess.run([str(venv/'bin/python'),'-m','pip','install','-r',str(root/'requirements.txt')],check=True)
 label='com.kamiwaza.federal-crm-outlook';plist=Path.home()/'Library/LaunchAgents'/(label+'.plist');plist.parent.mkdir(parents=True,exist_ok=True)
 job={'Label':label,'ProgramArguments':[str(venv/'bin/python'),str(private/'host_outlook.py')],'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':15,'Nice':10,'ProcessType':'Background','EnvironmentVariables':{'CRM_OUTLOOK_BINARY':str(private/'outlookcache'),'CRM_OUTLOOK_KEY_FILE':str(key),'GOMAXPROCS':'2'},'StandardErrorPath':str(private/'service.log'),'StandardOutPath':str(private/'service.log')}
 plist.write_bytes(plistlib.dumps(job));plist.chmod(0o600);domain='gui/'+str(os.getuid())
 subprocess.run(['launchctl','bootout',domain,str(plist)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 subprocess.run(['launchctl','bootstrap',domain,str(plist)],check=True)
 print('Installed read only reader at 127.0.0.1:8768. Private credential file: '+str(key))
if __name__=='__main__':main()
