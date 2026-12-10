from flask import Flask, request, redirect, render_template_string, abort
import sqlite3, secrets, os, time, hmac, hashlib, requests, logging
from datetime import datetime, timedelta

app = Flask(__name__)
DB = "vales.db"

# Render recoge estos mensajes en la sección Logs (Application Logs).
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("sistema_de_vale")

ADMIN = r'''<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sistema de Vale</title>
<style>
body{font-family:Arial;background:#f3f5f8;margin:0}.wrap{max-width:1100px;margin:auto;padding:18px}
.card{background:white;border-radius:18px;padding:20px;margin:14px 0;overflow:auto}
input{width:100%;padding:13px;box-sizing:border-box;margin:7px 0 12px;border:1px solid #ccd2da;border-radius:10px;font-size:16px}
button,.btn{display:inline-block;padding:13px 18px;background:#111827;color:white;border:0;border-radius:10px;font-weight:bold;text-decoration:none}
table{width:100%;border-collapse:collapse;min-width:850px}td,th{text-align:left;padding:9px;border-bottom:1px solid #eee}
.small{font-size:13px;color:#555}
</style>
<div class="wrap">
<div class="card"><h1>🎁 Sistema de Vale</h1>
<p>Total: <b>{{total}}</b> | Disponibles: <b>{{available}}</b> | Canjeados: <b>{{redeemed}}</b></p>
<a class="btn" href="/binance-test">Probar conexión con Binance</a>
<p class="small">Prueba de solo lectura. No compra, vende ni transfiere dinero.</p></div>
<div class="card"><h2>Crear vale</h2>
<form method="post" action="/admin/create">
<label>Monto USDT</label><input name="amount" type="number" min=".01" step=".01" value="50" required>
<label>Vencimiento (días)</label><input name="days" type="number" min="1" value="30" required>
<button>Generar vale</button></form></div>
<div class="card"><h2>Registro</h2><table>
<tr><th>Vale</th><th>USDT</th><th>Estado</th><th>Creado</th><th>Canjeado</th><th>Binance ID</th><th>IP</th></tr>
{% for v in vals %}<tr><td><a href="/admin/vale/{{v['code']}}">{{v['code']}}</a></td>
<td>{{'%.2f'|format(v['amount'])}}</td><td>{{v['status']}}</td><td>{{v['created_at']}}</td>
<td>{{v['redeemed_at'] or '-'}}</td><td>{{v['binance_id'] or '-'}}</td><td>{{v['redeemed_ip'] or '-'}}</td></tr>{% endfor %}
</table></div></div>'''

VALE = r'''<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Vale</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<style>body{font-family:Arial;background:#f3f5f8}.card{background:white;max-width:500px;margin:25px auto;padding:22px;border-radius:18px;text-align:center}.amount{font-size:40px;font-weight:800}.qr{display:flex;justify-content:center;margin:20px}</style>
<div class="card"><h1>🎁 Vale Digital</h1><div class="amount">{{'%.2f'|format(v['amount'])}} USDT</div><p>{{v['code']}}</p><div class="qr" id="qr"></div><p>Escanea este QR para canjear.</p></div>
<script>new QRCode(document.getElementById('qr'),{text:{{url|tojson}},width:240,height:240})</script>'''

CANJE = r'''<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Canjear Vale</title>
<style>body{font-family:Arial;background:#f3f5f8}.card{background:white;max-width:500px;margin:25px auto;padding:22px;border-radius:18px}.amount{text-align:center;font-size:40px;font-weight:800}input{width:100%;box-sizing:border-box;padding:14px;border:1px solid #ccd2da;border-radius:10px;font-size:17px}button{width:100%;padding:14px;margin-top:14px;background:#111827;color:white;border:0;border-radius:10px;font-weight:bold}.ok{background:#e8f7ed;color:#16743b;padding:9px;text-align:center;border-radius:20px}.bad{background:#fdecec;color:#b42318;padding:9px;text-align:center;border-radius:20px}</style>
<div class="card"><h1>🎁 Canjear Vale</h1><div class="amount">{{'%.2f'|format(v['amount'])}} USDT</div><p style="text-align:center">{{v['code']}}</p>
{% if v['status']=='DISPONIBLE' and not expired %}<div class="ok">DISPONIBLE</div><form method="post"><p>Binance ID</p><input name="binance_id" inputmode="numeric" required placeholder="Ej. 123456789"><button>Canjear Vale</button></form>
{% else %}<div class="bad">VALE NO DISPONIBLE</div>{% endif %}</div>'''

OK = r'''<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{font-family:Arial;background:#f3f5f8}.card{background:white;max-width:500px;margin:40px auto;padding:25px;border-radius:18px;text-align:center}.big{font-size:55px}</style><div class="card"><div class="big">✅</div><h1>Vale canjeado</h1><h2>{{'%.2f'|format(v['amount'])}} USDT</h2><p>Binance ID: <b>{{v['binance_id']}}</b></p><p>Modo prueba: no se movió dinero real.</p></div>'''

def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    c.execute('''CREATE TABLE IF NOT EXISTS vouchers(id INTEGER PRIMARY KEY,code TEXT UNIQUE,amount REAL,status TEXT,created_at TEXT,expires_at TEXT,binance_id TEXT,redeemed_at TEXT,redeemed_ip TEXT)''')
    # Actualiza bases existentes sin borrar los vales anteriores.
    columns = [row[1] for row in c.execute("PRAGMA table_info(vouchers)").fetchall()]
    if "redeemed_ip" not in columns:
        c.execute("ALTER TABLE vouchers ADD COLUMN redeemed_ip TEXT")
    c.commit(); return c

def newcode(): return "V-"+secrets.token_hex(3).upper()+"-"+secrets.token_hex(2).upper()
def client_ip():
    forwarded=request.headers.get("X-Forwarded-For","")
    return forwarded.split(",")[0].strip() if forwarded else (request.remote_addr or "")

@app.get("/")
def home(): return redirect("/admin")

@app.get("/admin")
def admin():
    c=db(); vals=c.execute("SELECT * FROM vouchers ORDER BY id DESC").fetchall()
    return render_template_string(ADMIN,vals=vals,total=len(vals),available=sum(v["status"]=="DISPONIBLE" for v in vals),redeemed=sum(v["status"]=="CANJEADO" for v in vals))

@app.post("/admin/create")
def create():
    try: amount=float(request.form["amount"]); days=int(request.form["days"])
    except (ValueError,KeyError): return "Datos inválidos",400
    if amount<=0 or days<=0: return "El monto y los días deben ser mayores que cero",400
    now=datetime.utcnow(); code=newcode(); c=db()
    c.execute("INSERT INTO vouchers(code,amount,status,created_at,expires_at,binance_id,redeemed_at,redeemed_ip) VALUES(?,?,?,?,?,?,?,?)",(code,amount,"DISPONIBLE",now.isoformat(),(now+timedelta(days=days)).isoformat(),"","","")); c.commit()
    return redirect("/admin/vale/"+code)

@app.get("/admin/vale/<code>")
def show(code):
    c=db(); v=c.execute("SELECT * FROM vouchers WHERE code=?",(code,)).fetchone()
    if not v: abort(404)
    return render_template_string(VALE,v=v,url=request.url_root.rstrip("/")+"/vale/"+code)

@app.route("/vale/<code>",methods=["GET","POST"])
def redeem(code):
    c=db(); v=c.execute("SELECT * FROM vouchers WHERE code=?",(code,)).fetchone()
    if not v: abort(404)
    expired=datetime.utcnow()>datetime.fromisoformat(v["expires_at"])
    if request.method=="POST" and v["status"]=="DISPONIBLE" and not expired:
        bid=request.form.get("binance_id","").strip()
        if not bid.isdigit() or not 5<=len(bid)<=20: return "Binance ID inválido",400
        cur=c.execute("UPDATE vouchers SET status='CANJEADO',binance_id=?,redeemed_at=?,redeemed_ip=? WHERE code=? AND status='DISPONIBLE'",(bid,datetime.utcnow().isoformat(),client_ip(),code)); c.commit()
        if cur.rowcount==1:
            v=c.execute("SELECT * FROM vouchers WHERE code=?",(code,)).fetchone()
            return render_template_string(OK,v=v)
        v=c.execute("SELECT * FROM vouchers WHERE code=?",(code,)).fetchone()
    return render_template_string(CANJE,v=v,expired=expired)

@app.get("/binance-test")
def binance_test():
    """Comprueba acceso Spot de solo lectura y registra detalles seguros en Render."""
    key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_API_SECRET", "")

    if not key or not secret:
        logger.error("Prueba Binance cancelada: falta BINANCE_API_KEY o BINANCE_API_SECRET.")
        return "<h2>❌ Faltan variables de Binance en Render.</h2><p>Revisa los nombres de las variables; nunca compartas sus valores.</p>", 500

    query = "recvWindow=5000&timestamp=" + str(int(time.time() * 1000))
    signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    url = "https://api.binance.com/api/v3/account?" + query + "&signature=" + signature

    try:
        logger.info("Iniciando prueba de conexión Binance Spot de solo lectura.")
        response = requests.get(
            url,
            headers={"X-MBX-APIKEY": key},
            timeout=20
        )

        if response.ok:
            logger.info("Prueba Binance correcta: HTTP %s.", response.status_code)
            return "<h2>✅ Conexión con Binance exitosa.</h2><p>Prueba de solo lectura; no se movió dinero.</p>"

        # Registrar únicamente el código y el mensaje de error; nunca la URL firmada ni las claves.
        try:
            body = response.json()
            error_code = body.get("code", "sin código") if isinstance(body, dict) else "sin código"
            error_message = body.get("msg", "sin mensaje") if isinstance(body, dict) else "respuesta no JSON"
        except ValueError:
            error_code = "no disponible"
            error_message = response.text[:300].replace(key, "[CLAVE OCULTA]").replace(secret, "[SECRETO OCULTO]")

        logger.error("Binance rechazó la solicitud: HTTP %s; código=%s; mensaje=%s", response.status_code, error_code, str(error_message)[:300])

        if response.status_code == 451:
            return "<h2>❌ Binance respondió HTTP 451.</h2><p>La solicitud está restringida por motivos de acceso o región. Este resultado no demuestra que tus claves estén incorrectas. No actives permisos de trading ni retiros.</p><p>Revisa Render → Logs para ver el detalle registrado.</p>", 502
        if response.status_code in (401, 403):
            return f"<h2>❌ Binance respondió HTTP {response.status_code}.</h2><p>Revisa la autenticación y los permisos de lectura de la API. Consulta Render → Logs para ver el código de Binance.</p>", 502
        return f"<h2>❌ Binance respondió HTTP {response.status_code}.</h2><p>El detalle quedó registrado en Render → Logs. No se movió dinero.</p>", 502

    except requests.Timeout:
        logger.exception("Tiempo de espera agotado al conectar con Binance.")
        return "<h2>❌ Tiempo de espera agotado al conectar con Binance.</h2><p>Revisa Render → Logs.</p>", 502
    except requests.RequestException as exc:
        logger.error("Error de red al conectar con Binance; tipo=%s", type(exc).__name__)
        return "<h2>❌ No se pudo conectar con Binance.</h2><p>El detalle quedó registrado en Render → Logs.</p>", 502
    except Exception:
        logger.exception("Error inesperado durante la prueba de Binance.")
        return "<h2>❌ Error interno durante la prueba.</h2><p>Revisa Render → Logs.</p>", 500

if __name__=="__main__": db(); app.run(host="0.0.0.0",port=5000)
