# Videy Cliente API — Guía para Agentes de IA

Este documento describe de forma completa y precisa cómo integrarse con la **Videy Cliente API**,
una capa local sobre [videy.co](https://videy.co) que gestiona múltiples cuentas, almacena videos
en SQLite y cifra toda la comunicación con AES-256-GCM.

---

## Índice

1. [Arquitectura general](#1-arquitectura-general)
2. [Seguridad obligatoria](#2-seguridad-obligatoria)
3. [Crear y autenticar cuentas](#3-crear-y-autenticar-cuentas)
4. [Gestión de cuentas locales](#4-gestión-de-cuentas-locales)
5. [Subir videos](#5-subir-videos)
6. [Consultar y gestionar videos](#6-consultar-y-gestionar-videos)
7. [Sincronización con Videy](#7-sincronización-con-videy)
8. [Referencia completa de endpoints](#8-referencia-completa-de-endpoints)
9. [Ejemplos de código](#9-ejemplos-de-código)
10. [Errores comunes](#10-errores-comunes)

---

## 1. Arquitectura general

```
Tu agente / servicio
        │
        │  HTTPS local (cifrado AES-256-GCM)
        ▼
Videy Cliente API  (FastAPI · SQLite · puerto configurable, ej: 8001)
        │
        │  HTTPS
        ▼
api.videy.co  /  videy.co  /  cdn.videy.co
```

- **Base URL local:** `http://localhost:8001` (o el puerto que esté corriendo)
- **CDN de videos:** `https://cdn.videy.co/{slug}.mp4`
- **Frontend web:** `http://localhost:8001/` (interfaz visual opcional)
- **Docs interactivos:** `http://localhost:8001/docs` (sin cifrado, solo para explorar)

---

## 2. Seguridad obligatoria

**Todas las peticiones a la API (excepto `/` y `/static/`) requieren dos mecanismos de seguridad:**

### 2.1 Header de autenticación

Cada petición debe incluir:

```
X-Client-Secret: <hex(SHA-256("1003.Pazw"))>
```

El valor fijo es:
```
X-Client-Secret: 17f01715793d5a46d890f6d759c66b3a92c2f7422b6b43c2e7f1d5c8a9f3e2b1
```

> **Nota para agentes:** Calcúlalo dinámicamente con `SHA-256("1003.Pazw")` para no hardcodear el hash.
> El servidor rechaza cualquier petición sin este header con `HTTP 401`.

### 2.2 Cifrado de body JSON (AES-256-GCM)

- **Clave AES:** derivada de `"1003.Pazw"` con PBKDF2-SHA256, sal `"videy-cliente-v1-salt"`, 100 000 iteraciones, 32 bytes.
- **Formato cifrado:** `base64( IV[12 bytes] + ciphertext + GCM-tag[16 bytes] )`
- **Request cifrado:** `{ "enc": "<base64>" }`
- **Response cifrado:** `{ "enc": "<base64>" }` — todos los responses JSON llegan cifrados.

Las peticiones **multipart** (subida de archivos) solo necesitan el header; el cuerpo binario no se cifra.
Las peticiones **GET/DELETE sin body** solo necesitan el header; el response sí llega cifrado.

### 2.3 Esquema de derivación de clave (Python)

```python
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import os, base64, json

SECRET  = "1003.Pazw"
SALT    = b"videy-cliente-v1-salt"

kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=SALT, iterations=100_000)
AES_KEY = kdf.derive(SECRET.encode())

def encrypt(data: dict) -> str:
    iv = os.urandom(12)
    ct = AESGCM(AES_KEY).encrypt(iv, json.dumps(data).encode(), None)
    return base64.b64encode(iv + ct).decode()

def decrypt(token: str) -> dict:
    raw = base64.b64decode(token)
    pt  = AESGCM(AES_KEY).decrypt(raw[:12], raw[12:], None)
    return json.loads(pt)
```

### 2.4 Esquema de derivación de clave (JavaScript)

```js
const SECRET = "1003.Pazw";
const SALT   = "videy-cliente-v1-salt";
const te     = s => new TextEncoder().encode(s);

const keyMat = await crypto.subtle.importKey("raw", te(SECRET), "PBKDF2", false, ["deriveKey"]);
const aesKey = await crypto.subtle.deriveKey(
  { name:"PBKDF2", salt:te(SALT), iterations:100000, hash:"SHA-256" },
  keyMat, { name:"AES-GCM", length:256 }, false, ["encrypt","decrypt"]
);

async function encrypt(data) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = await crypto.subtle.encrypt({ name:"AES-GCM", iv }, aesKey, te(JSON.stringify(data)));
  const out = new Uint8Array(12 + ct.byteLength);
  out.set(iv); out.set(new Uint8Array(ct), 12);
  return btoa(String.fromCharCode(...out));
}

async function decrypt(token) {
  const raw = Uint8Array.from(atob(token), c => c.charCodeAt(0));
  const pt  = await crypto.subtle.decrypt({ name:"AES-GCM", iv:raw.slice(0,12) }, aesKey, raw.slice(12));
  return JSON.parse(new TextDecoder().decode(pt));
}
```

---

## 3. Crear y autenticar cuentas

### 3.1 Crear cuenta nueva en Videy

```
POST /auth/signup?set_active=true
Content-Type: application/json
X-Client-Secret: <hash>

Body cifrado (antes de cifrar):
{
  "email": "usuario@ejemplo.com",
  "password": "miContraseña123"
}
```

**Response (descifrado):**
```json
{
  "id": 1,
  "email": "usuario@ejemplo.com",
  "token_key": "tjY240AxJupy0LKA",
  "token_secret": "Cwyiqqevhqb1GwGw",
  "is_active": true,
  "message": "Cuenta creada y guardada."
}
```

- `set_active=true` (defecto): activa esta cuenta para operaciones futuras.
- `set_active=false`: guarda la cuenta sin activarla.

### 3.2 Login con cuenta existente

```
POST /auth/login?set_active=true
Content-Type: application/json
X-Client-Secret: <hash>

Body cifrado (antes de cifrar):
{
  "email": "usuario@ejemplo.com",
  "password": "miContraseña123"
}
```

**Response (descifrado):** igual que signup.

> Si la cuenta ya existe localmente, actualiza los tokens. Si no existe, la crea.

---

## 4. Gestión de cuentas locales

### 4.1 Listar todas las cuentas

```
GET /accounts
X-Client-Secret: <hash>
```

**Response (descifrado):**
```json
[
  {
    "id": 1,
    "email": "cuenta1@ejemplo.com",
    "token_key": "tjY240AxJupy0LKA",
    "token_secret": "Cwyiqqevhqb1GwGw",
    "is_active": true,
    "created_at": "2026-03-26T15:00:00+00:00"
  },
  {
    "id": 2,
    "email": "cuenta2@ejemplo.com",
    "token_key": "M4L47hUkiRjukSE2",
    "token_secret": "hsSkhSsbTDsjqmKV",
    "is_active": false,
    "created_at": "2026-03-26T16:00:00+00:00"
  }
]
```

### 4.2 Activar una cuenta

```
POST /accounts/{id}/set-active
X-Client-Secret: <hash>
```

Desactiva todas las demás. La cuenta activa se usa por defecto en subidas y sincronizaciones.

### 4.3 Consultar info live de una cuenta en Videy

```
GET /accounts/{id}/info
X-Client-Secret: <hash>
```

**Response (descifrado):**
```json
{
  "email": "cuenta1@ejemplo.com",
  "created": 1773609172970,
  "status": true
}
```

### 4.4 Eliminar cuenta local

```
DELETE /accounts/{id}
X-Client-Secret: <hash>
```

- Responde `HTTP 204` (sin body).
- **No elimina la cuenta en Videy**, solo la borra de la DB local.
- Los videos de esa cuenta quedan con `account_id = null`.

---

## 5. Subir videos

```
POST /videos/upload
X-Client-Secret: <hash>
Content-Type: multipart/form-data

Campos del formulario:
  file       → archivo de video (requerido)
  name       → nombre personalizado (opcional; usa el slug de Videy si se omite)
  account_id → ID de cuenta local (opcional; usa la cuenta activa si se omite)
```

**Response (descifrado):**
```json
{
  "slug": "OkbtMk2a1",
  "name": "Mi video de prueba",
  "url": "https://cdn.videy.co/OkbtMk2a1.mp4",
  "account_email": "cuenta1@ejemplo.com",
  "message": "Video subido."
}
```

**Notas importantes:**
- El body es `multipart/form-data`, **no** se cifra el archivo.
- Solo se requiere el header `X-Client-Secret`.
- La URL del video siempre sigue el patrón: `https://cdn.videy.co/{slug}.mp4`
- El `slug` es el ID único asignado por Videy (ej: `OkbtMk2a1`).

**Ejemplo con Python (requests):**
```python
import hashlib, requests

SECRET_HASH = hashlib.sha256(b"1003.Pazw").hexdigest()
headers = {"X-Client-Secret": SECRET_HASH}

with open("video.mp4", "rb") as f:
    resp = requests.post(
        "http://localhost:8001/videos/upload",
        headers=headers,
        files={"file": ("video.mp4", f, "video/mp4")},
        data={"name": "Mi video", "account_id": "1"},  # opcionales
    )

# El response viene cifrado
from security import decrypt  # módulo local del proyecto
data = decrypt(resp.json()["enc"])
print(data["url"])  # https://cdn.videy.co/OkbtMk2a1.mp4
```

---

## 6. Consultar y gestionar videos

### 6.1 Listar todos los videos

```
GET /videos
GET /videos?account_id=1        ← filtrar por cuenta
X-Client-Secret: <hash>
```

**Response (descifrado):**
```json
[
  {
    "slug": "OkbtMk2a1",
    "name": "Mi video de prueba",
    "url": "https://cdn.videy.co/OkbtMk2a1.mp4",
    "created_at": "2026-03-26T15:44:02+00:00",
    "videy_created_ms": 1773714222479,
    "synced_from_videy": false,
    "account_id": 1,
    "account_email": "cuenta1@ejemplo.com"
  }
]
```

### 6.2 Obtener un video por slug

```
GET /videos/{slug}
X-Client-Secret: <hash>
```

### 6.3 Renombrar un video localmente

```
PATCH /videos/{slug}?name=Nuevo%20nombre
X-Client-Secret: <hash>
```

Solo cambia el nombre en la DB local, no afecta Videy.

### 6.4 Eliminar un video de la DB local

```
DELETE /videos/{slug}
X-Client-Secret: <hash>
```

- Responde `HTTP 204`.
- **No elimina el video de Videy ni del CDN.**

---

## 7. Sincronización con Videy

Sincroniza los videos existentes en una cuenta de Videy hacia la DB local.
Solo agrega los que aún no existen; nunca sobreescribe nombres personalizados.

```
GET /accounts/{id}/sync
X-Client-Secret: <hash>
```

**Response (descifrado):**
```json
{
  "account_id": 1,
  "account_email": "cuenta1@ejemplo.com",
  "synced": 3,
  "total_remote": 4
}
```

- `synced`: cuántos videos nuevos se agregaron a la DB local.
- `total_remote`: cuántos videos tiene esa cuenta en Videy.

---

## 8. Referencia completa de endpoints

| Método | Ruta | Auth header | Body cifrado | Descripción |
|--------|------|-------------|--------------|-------------|
| `POST` | `/auth/signup` | ✓ | ✓ | Crear cuenta nueva en Videy |
| `POST` | `/auth/login` | ✓ | ✓ | Login con cuenta existente |
| `GET` | `/accounts` | ✓ | — | Listar cuentas locales |
| `GET` | `/accounts/{id}` | ✓ | — | Detalle de una cuenta |
| `POST` | `/accounts/{id}/set-active` | ✓ | — | Activar cuenta por defecto |
| `GET` | `/accounts/{id}/info` | ✓ | — | Info live de la cuenta en Videy |
| `GET` | `/accounts/{id}/sync` | ✓ | — | Sincronizar videos de esa cuenta |
| `DELETE` | `/accounts/{id}` | ✓ | — | Eliminar cuenta local (204) |
| `POST` | `/videos/upload` | ✓ | multipart | Subir video a Videy |
| `GET` | `/videos` | ✓ | — | Listar videos (con filtro opcional) |
| `GET` | `/videos/{slug}` | ✓ | — | Detalle de un video |
| `PATCH` | `/videos/{slug}?name=` | ✓ | — | Renombrar video localmente |
| `DELETE` | `/videos/{slug}` | ✓ | — | Eliminar de DB local (204) |
| `GET` | `/` | — | — | Frontend web (HTML) |
| `GET` | `/docs` | — | — | Documentación interactiva Swagger |

---

## 9. Ejemplos de código

### Cliente Python completo

```python
import hashlib, os, base64, json, requests
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ── Configuración ──────────────────────────────────────────────
BASE_URL   = "http://localhost:8001"
RAW_SECRET = "1003.Pazw"
SALT       = b"videy-cliente-v1-salt"

kdf     = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=SALT, iterations=100_000)
AES_KEY = kdf.derive(RAW_SECRET.encode())
X_SECRET = hashlib.sha256(RAW_SECRET.encode()).hexdigest()

# ── Cifrado ────────────────────────────────────────────────────
def encrypt(data: dict) -> str:
    iv = os.urandom(12)
    ct = AESGCM(AES_KEY).encrypt(iv, json.dumps(data).encode(), None)
    return base64.b64encode(iv + ct).decode()

def decrypt(token: str) -> dict:
    raw = base64.b64decode(token)
    pt  = AESGCM(AES_KEY).decrypt(raw[:12], raw[12:], None)
    return json.loads(pt)

# ── Requests ───────────────────────────────────────────────────
def api_get(path: str) -> dict | list:
    r = requests.get(BASE_URL + path, headers={"X-Client-Secret": X_SECRET})
    r.raise_for_status()
    if r.status_code == 204: return None
    return decrypt(r.json()["enc"])

def api_post(path: str, body: dict = None) -> dict:
    headers = {"X-Client-Secret": X_SECRET}
    if body:
        headers["Content-Type"] = "application/json"
        payload = json.dumps({"enc": encrypt(body)})
    else:
        payload = None
    r = requests.post(BASE_URL + path, headers=headers, data=payload)
    r.raise_for_status()
    if r.status_code == 204: return None
    return decrypt(r.json()["enc"])

def api_delete(path: str) -> None:
    r = requests.delete(BASE_URL + path, headers={"X-Client-Secret": X_SECRET})
    r.raise_for_status()

def upload_video(file_path: str, name: str = None, account_id: int = None) -> dict:
    headers = {"X-Client-Secret": X_SECRET}
    data = {}
    if name:       data["name"]       = name
    if account_id: data["account_id"] = str(account_id)
    with open(file_path, "rb") as f:
        filename = os.path.basename(file_path)
        r = requests.post(
            BASE_URL + "/videos/upload",
            headers=headers,
            files={"file": (filename, f, "video/mp4")},
            data=data,
        )
    r.raise_for_status()
    return decrypt(r.json()["enc"])

# ── Uso ────────────────────────────────────────────────────────
# 1. Login
cuenta = api_post("/auth/login?set_active=true", {
    "email": "usuario@ejemplo.com",
    "password": "miPassword"
})
print(f"Cuenta ID: {cuenta['id']}, activa: {cuenta['is_active']}")

# 2. Subir video
resultado = upload_video("mi_video.mp4", name="Video de presentación")
print(f"URL: {resultado['url']}")

# 3. Listar videos
videos = api_get("/videos")
for v in videos:
    print(f"  [{v['slug']}] {v['name']} → {v['url']}")

# 4. Sincronizar
sync = api_get(f"/accounts/{cuenta['id']}/sync")
print(f"Sincronizados: {sync['synced']} nuevos")
```

### Flujo completo para múltiples cuentas (Python)

```python
# Agregar varias cuentas
cuentas_config = [
    ("cuenta1@mail.com", "pass1"),
    ("cuenta2@mail.com", "pass2"),
]

ids = []
for email, password in cuentas_config:
    c = api_post("/auth/login?set_active=false", {"email": email, "password": password})
    ids.append(c["id"])
    print(f"Cuenta guardada: {email} → ID {c['id']}")

# Activar la primera
api_post(f"/accounts/{ids[0]}/set-active")

# Subir video a la cuenta 2 específicamente
res = upload_video("clip.mp4", name="Mi clip", account_id=ids[1])
print(res["url"])

# Sincronizar todas las cuentas
for cid in ids:
    s = api_get(f"/accounts/{cid}/sync")
    print(f"ID {cid}: {s['synced']} nuevos de {s['total_remote']}")

# Todos los videos de la cuenta 1
vids = api_get(f"/videos?account_id={ids[0]}")
print(f"Videos cuenta 1: {len(vids)}")
```

---

## 10. Errores comunes

| Código | Causa | Solución |
|--------|-------|----------|
| `401` | Header `X-Client-Secret` ausente o incorrecto | Verificar que el hash SHA-256 de `"1003.Pazw"` sea correcto |
| `400` | Error al descifrar payload | Verificar clave PBKDF2, salt y formato base64 |
| `400` | Credenciales de Videy incorrectas | Verificar email/password de la cuenta Videy |
| `400` | Sin cuenta activa | Llamar `POST /accounts/{id}/set-active` primero |
| `404` | Video o cuenta no encontrado | Verificar slug/ID; sincronizar con `/accounts/{id}/sync` |
| `502` | Error al conectar con Videy | Videy puede estar caído; reintentar |
| `204` | Delete exitoso | Sin body en la respuesta, es correcto |

### Flujo recomendado para un agente nuevo

```
1. POST /auth/login          → guardar ID de cuenta
2. GET  /accounts/{id}/sync  → importar videos existentes
3. GET  /videos              → leer catálogo completo
4. POST /videos/upload       → subir nuevos videos
5. GET  /videos/{slug}       → consultar video específico
```

---

## Datos clave de referencia

| Dato | Valor |
|------|-------|
| Clave compartida | `1003.Pazw` |
| Algoritmo de cifrado | AES-256-GCM |
| Derivación de clave | PBKDF2-SHA256, 100 000 iter |
| Salt PBKDF2 | `videy-cliente-v1-salt` |
| Header de auth | `X-Client-Secret: hex(SHA256(clave))` |
| CDN de videos | `https://cdn.videy.co/{slug}.mp4` |
| API de Videy | `https://api.videy.co` |
| Base URL local | `http://localhost:8001` |
| DB local | SQLite → `videy.db` |
