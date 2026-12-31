"""Isolated public-page headless reader. Never connects to an existing profile.
Read-only browsing and variant selectors; no purchase, restock, login or form submit.
Stop on explicit access block, security challenge, or rate limit. Do not retry via another identity.
"""
import base64, hashlib, json, os, secrets, shutil, socket, struct, subprocess, tempfile, time, signal
from urllib.parse import urlsplit
from urllib.request import urlopen

class AccessRestricted(RuntimeError):pass
class TransportLost(RuntimeError):pass

class CDP:
    def __init__(self,url):
        u=urlsplit(url)
        if u.scheme!='ws' or u.hostname!='127.0.0.1':raise ValueError('only local temporary Chrome')
        self.sock=socket.create_connection((u.hostname,u.port),timeout=60)
        self.buffer=bytearray();self.dead=False
        key=base64.b64encode(secrets.token_bytes(16)).decode()
        path=u.path+('?' + u.query if u.query else '')
        req=(f'GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n'
             f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n')
        try:
            self.sock.sendall(req.encode())
            while b'\r\n\r\n' not in self.buffer:
                if len(self.buffer)>65536:raise ValueError('oversized websocket headers')
                self.buffer.extend(self._receive())
            raw,_,rest=bytes(self.buffer).partition(b'\r\n\r\n')
            self.buffer=bytearray(rest)
            status,*lines=raw.decode('ascii').split('\r\n')
            headers=dict((k.lower(),v.strip()) for k,v in (l.split(':',1) for l in lines))
            token=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            if status.split()[1:2]!=['101'] or headers.get('sec-websocket-accept')!=token:
                raise ValueError('local websocket refused')
        except Exception:
            self.dead=True;self.sock.close();raise
        self.n=0
    def _lost(self,why):
        self.dead=True
        try:self.sock.close()
        except OSError:pass
        raise TransportLost(str(why))
    def _receive(self):
        if self.dead:raise TransportLost('closed local CDP session')
        try:data=self.sock.recv(65536)
        except OSError as exc:self._lost(exc)
        if not data:self._lost('local CDP connection closed')
        return data
    def exact(self,n):
        while len(self.buffer)<n:self.buffer.extend(self._receive())
        result=bytes(self.buffer[:n]);del self.buffer[:n]
        return result
    def send_frame(self, op, data):
        if self.dead:raise TransportLost('closed local CDP session')
        length=len(data);mask=secrets.token_bytes(4)
        h=bytes([0x80|op])
        if length<126:h+=bytes([0x80|length])
        elif length<65536:h+=bytes([0x80|126])+struct.pack('!H',length)
        else:h+=bytes([0x80|127])+struct.pack('!Q',length)
        try:self.sock.sendall(h+mask+bytes(v^mask[i%4] for i,v in enumerate(data)))
        except OSError as exc:self._lost(exc)
    def recv_frame(self):
        h=self.exact(2)
        fin=bool(h[0]&0x80);op=h[0]&15;length=h[1]&127
        if h[0]&0x70 or h[1]&128 or op not in (0,1,8,9,10):self._lost('invalid local CDP frame header')
        if op>=8 and (not fin or length>125):self._lost('invalid local CDP control frame')
        if length==126:length=struct.unpack('!H',self.exact(2))[0]
        if length==127:length=struct.unpack('!Q',self.exact(8))[0]
        if length>32*1024*1024:self._lost('oversized local CDP frame')
        return fin,op,self.exact(length)
    def message(self):
        chunks=[];started=False;total=0
        while True:
            fin,op,data=self.recv_frame()
            if op==8:self._lost('local CDP connection closed')
            if op==9:self.send_frame(10,data);continue
            if op==10:continue
            if (op==0 and not started) or (op==1 and started):self._lost('invalid local CDP continuation')
            started=True;chunks.append(data);total+=len(data)
            if total>32*1024*1024:self._lost('oversized local CDP message')
            if fin:
                try:r=json.loads(b''.join(chunks).decode('utf-8'))
                except (UnicodeError,ValueError) as exc:self._lost(exc)
                if not isinstance(r,dict):self._lost('invalid local CDP message')
                return r
    def call(self,method,params=None):
        self.n+=1;n=self.n
        self.send_frame(1,json.dumps({'id':n,'method':method,'params':params or {}}).encode())
        while True:
            r=self.message()
            if r.get('id')==n:
                if 'error' in r:raise RuntimeError(r['error'])
                return r.get('result',{})
    def evaluate(self,expr):
        r=self.call('Runtime.evaluate',{'expression':expr,'returnByValue':True,'awaitPromise':True})
        if r.get('exceptionDetails'):raise RuntimeError(r['exceptionDetails'])
        return r.get('result',{}).get('value')
    def close(self):
        try:
            if not self.dead:self.send_frame(8,b'')
        except TransportLost:pass
        finally:
            self.dead=True;self.sock.close()

class PublicChrome:
    def __init__(self,chrome=None):
        explicit=chrome or os.environ.get("PUBLIC_CHROME")
        names=[explicit] if explicit else [
            shutil.which("google-chrome-stable"),shutil.which("google-chrome"),
            "/opt/google/chrome/chrome",shutil.which("chromium"),shutil.which("chromium-browser"),
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
        self.candidates=list(dict.fromkeys(p for p in names if p and os.path.isfile(p) and os.access(p,os.X_OK)))
        self.proc=None;self.dir=None;self.err=None;self.cdp=None

    def __enter__(self):
        if not self.candidates:
            raise RuntimeError("No installed Chrome/Chromium executable found")
        errors=[]
        for binary in self.candidates:
            self.dir=tempfile.TemporaryDirectory(prefix="buyer-audit-headless-",ignore_cleanup_errors=True)
            errpath=os.path.join(self.dir.name,"browser-stderr.log")
            self.err=open(errpath,"wb")
            # Keep mail passwords and other workflow secrets out of browser
            # subprocess environment. An isolated profile and sandbox remain.
            env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL","LC_CTYPE","TMPDIR","TMP","TEMP") if k in os.environ}
            env["HOME"]=self.dir.name
            env["XDG_CONFIG_HOME"]=self.dir.name
            try:
                self.proc=subprocess.Popen([binary,"--headless","--no-first-run","--no-default-browser-check",
                    "--disable-extensions","--disable-background-networking","--disable-gpu","--disable-dev-shm-usage",
                    "--window-size=1440,900","--remote-debugging-address=127.0.0.1","--remote-debugging-port=0",
                    "--user-data-dir="+self.dir.name,"about:blank"],
                    stdout=subprocess.DEVNULL,stderr=self.err,start_new_session=True,env=env)
                path=os.path.join(self.dir.name,"DevToolsActivePort")
                for _ in range(150):
                    if os.path.isfile(path):break
                    if self.proc.poll() is not None:raise RuntimeError("browser exited "+str(self.proc.returncode))
                    time.sleep(.1)
                if not os.path.isfile(path):raise RuntimeError("no local DevTools port")
                with open(path) as f:p=int(f.readline().strip())
                with urlopen(f"http://127.0.0.1:{p}/json/list",timeout=5) as r:pages=json.load(r)
                tab=next(x for x in pages if x.get("type")=="page")
                self.cdp=CDP(tab["webSocketDebuggerUrl"])
                self.cdp.call("Page.enable")
                self.cdp.call("Emulation.setDeviceMetricsOverride",{"width":1440,"height":900,"deviceScaleFactor":1,"mobile":False})
                return self
            except Exception as exc:
                try:
                    self.err.flush()
                    with open(errpath,"rb") as f:
                        detail=f.read()[-1600:].decode("utf-8",errors="replace")
                    # No account/profile or workflow credentials were passed
                    # to the browser; bounded startup diagnostics only.
                    detail=detail.replace(self.dir.name,"<temporary-profile>")
                except OSError:detail=""
                errors.append(os.path.basename(binary)+": "+str(exc)+" "+detail)
                self.__exit__(None,None,None)
        raise RuntimeError("Installed headless browser startup failed: "+" | ".join(errors)[-2500:])

    def __exit__(self,*_):
        try:
            if self.cdp is not None:
                try:self.cdp.close()
                except Exception:pass
        finally:
            self.cdp=None
            if self.proc is not None:
                try:os.killpg(self.proc.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:os.killpg(self.proc.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    self.proc.wait()
                self.proc=None
            if self.err is not None:
                self.err.close();self.err=None
            time.sleep(.4)
            if self.dir is not None:
                self.dir.cleanup();self.dir=None

    def get(self,url,timeout=25):
        if not url.startswith('https://'):raise ValueError('public HTTPS only')
        result=self.cdp.call('Page.navigate',{'url':url})
        if result.get('errorText'):raise RuntimeError(result['errorText'])
        limit=time.monotonic()+timeout
        while time.monotonic()<limit:
            info=self.cdp.evaluate("""(() => ({href:location.href,title:document.title,
            ready:document.readyState,text:document.body?.innerText?.slice(0,600)||'',
            pageStatus:performance.getEntriesByType('navigation')[0]?.responseStatus||0,
            hasControls:!!document.querySelector('.card-item-addcart, .variations_form,table.FS2_additional_image_tableVariation_table,button[data-title-product]')}))()""")
            if info:
                if info.get('pageStatus') in (401,403,429):raise AccessRestricted(str(info))
                txt=(info.get('title','')+' '+info.get('text','')).lower()
                if any(x in txt for x in ('too many requests','access denied','403 forbidden','performing security verification','verify you are human','attention required!','just a moment...')):
                    raise AccessRestricted(txt[:150])
                if (urlsplit(info.get('href','')).hostname==urlsplit(url).hostname and (info.get('ready')=='complete' or info.get('hasControls'))):
                    return info
            time.sleep(.2)
        raise RuntimeError('public page did not load: '+str(info)[:350])
    def read(self,script):
        return self.cdp.evaluate('('+script+')()')

class PublicChromeBatch:
    """One restart at most for a broken local transport; never on access blocks."""
    def __init__(self,factory=PublicChrome):
        self.factory=factory;self.chrome=None;self.restarted=False
    def __enter__(self):
        self.chrome=self.factory().__enter__()
        return self
    def __exit__(self,*args):
        if self.chrome is not None:self.chrome.__exit__(*args)
        self.chrome=None
    def observe(self,observer,*args):
        try:return observer(self.chrome,*args)
        except TransportLost:
            if self.restarted:raise
            self.restarted=True
            self.__exit__(None,None,None)
            try:self.chrome=self.factory().__enter__()
            except Exception as exc:raise TransportLost("local browser restart failed") from exc
            return observer(self.chrome,*args)
