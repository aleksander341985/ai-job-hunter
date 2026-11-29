# AI Job Hunter 🎯

**Tu reclutador personal con IA, 24/7.** Lee las alertas de empleo que llegan a tu Gmail (LinkedIn, Indeed,
Computrabajo, Glassdoor, Bumeran, AIRA, HiringRoom, EY, Get on Board…), evalúa **cada oferta** frente a tu perfil, ordena tu
bandeja con etiquetas y, cuando una oferta vale la pena, **genera en un clic un CV adaptado al puesto**, sin inventar nada.

> Autor: **Juvenal Silva** · [LinkedIn](https://www.linkedin.com/in/juvenal-aleksander-silva-huaycochea-b64353347/)
>
> 🌐 Página del proyecto: <https://aleksander341985.github.io/ai-job-hunter/>

![Dashboard de AI Job Hunter (datos de demostración)](docs/img/dashboard.png)

---

## El problema

Si estás buscando empleo, conoces la escena: te suscribes a alertas en 10–20 portales y tu bandeja se llena de
**cientos de correos por semana**. La mayoría trae puestos que no tienen nada que ver contigo (un "Jefe de Tienda" en
una alerta de "Gerente de TI"), y las pocas ofertas buenas se pierden entre el ruido o se ven tarde. Además, cada
postulación pide un CV ajustado al aviso, algo que toma tiempo hacer bien.

## La solución

```
GMAIL ─► 1. FILTRADO ────────► 2. IA (Claude) ─────► 3. COMPATIBILIDAD ─► 4. DASHBOARD + ACCIONES
         · detecta portales      · extrae cada oferta   · puntaje 0–100       · ranking y filtros
         · alerta vs. proceso    · requisitos, sueldo,  · pesos               · etiquetas en Gmail
         · sin duplicados          modalidad, enlace      configurables       · resumen diario
                                 · evaluación y         · recomendación       · alertas inmediatas
                                   recomendación                              · CV adaptado en PDF
```

| | Funcionalidad |
|---|---|
| 📬 | **Lectura automática de Gmail** (OAuth): histórico de 60 días y **tiempo real** con Gmail `watch` + Google Pub/Sub. Reconoce 20+ portales, **descubre nuevos** solo y puedes **agregar tus propias bolsas de trabajo** desde Configuración (se buscan también sus correos de los últimos 60 días). |
| 🧠 | **Análisis con IA de cada oferta**, aunque un correo traiga 13: puesto, empresa, sector, ubicación, modalidad, sueldo, experiencia, conocimientos, responsabilidades y enlace para postular. |
| 📊 | **Puntaje 0–100 con pesos configurables**: experiencia 30 %, técnica 25 %, nivel 15 %, sueldo 15 %, modalidad 10 %, crecimiento 5 %. Si la oferta no publica un dato (típicamente el sueldo), **su peso se redistribuye** en vez de castigarla. |
| 🏷️ | **Etiquetas en Gmail**: *Pendiente revisión*, *Para eliminar*, *En proceso* (tus postulaciones) e *Histórico* (rechazos). **Nunca borra correos.** |
| 📄 | **CV adaptado en PDF** (1 columna, apto para ATS, máx. 2 páginas, en el idioma del aviso) generado solo cuando pulsas el botón. |
| 🔔 | **Resumen diario** a las 8:00 y **alerta inmediata** cuando llega una oferta ≥ 85 %. |
| 🎯 | **Tus puestos objetivo**, editables desde la web: una oferta con uno de ellos cuenta como alineada a tu búsqueda, aunque no sea de Tecnología. |
| 🗂️ | **Dashboard**: top 10, ofertas por empresa, sueldo y nivel, pendientes de postular, procesos en curso, descartadas, filtros por puesto objetivo y estados (nueva, guardada, postulada, descartada). |

| Detalle de una oferta | CV adaptado | Resumen diario |
|---|---|---|
| ![Detalle](docs/img/oferta.png) | ![CV adaptado](docs/img/cv-adaptado.png) | ![Resumen diario](docs/img/resumen-diario.png) |

> Todas las capturas usan **datos de demostración** (candidata y empresas ficticias).

---

## Decisiones de diseño destacadas

### 1. La IA no puede inventar experiencia
El CV adaptado es lo más delicado: un CV con datos falsos perjudica al candidato. Por eso la IA **no escribe el CV**,
solo **propone** y la app **verifica**:
- Empresas, cargos, fechas y estudios se copian tal cual del CV base (`config/cv_base.yaml`); la IA no los toca.
- Cada viñeta reescrita debe **citar el id de la viñeta original** (`E1.7`, `E2.3`…) de la que proviene.
- Se rechaza cualquier **cifra** o **sigla** (SAP, PMP, AWS…) que no exista en el CV base o en el *banco de logros*,
  aunque el aviso la pida. En ese caso se usa el texto original y se informa como "ajuste de seguridad".

### 2. Costo controlado: el modelo adecuado para cada tarea
- **Claude Haiku 5.5** analiza los correos (alto volumen, tarea estructurada).
- **Claude Sonnet 5.5** solo redacta el CV adaptado (bajo volumen, alta calidad).
- Salida estructurada (JSON Schema) con un esquema deliberadamente simple, *prompt caching* del perfil, enlaces
  compactados en marcadores `[L1]` para ahorrar tokens, y prefiltro que evita llamar a la IA cuando el correo no tiene
  nada de tecnología.
- Cloud Run con **cobro por uso** (CPU solo durante cada solicitud). El trabajo largo avanza por tramos dentro de las
  notificaciones de Gmail y la sincronización programada.
- Resultado en uso real: de ~USD 45/mes a **~USD 3–4/mes** de IA, e infraestructura dentro de la capa gratuita.

### 3. Robustez en producción
- **Idempotencia**: un correo nunca se procesa dos veces; una oferta repetida en varios portales se agrupa ("visto 3×").
- **Candado compartido en la base de datos** para que solo una copia procese durante los redespliegues.
- **Transacciones cortas**: la base de datos no queda esperando mientras responde la IA.
- **Degradación elegante**: si la IA falla o no hay saldo, la app sigue con un **motor de reglas** propio.
- **Seguridad**: dashboard con contraseña, Pub/Sub autenticado con OIDC, secretos en Secret Manager, permiso
  `gmail.modify` (no permite borrado definitivo) y política de privacidad pública.

## Arquitectura

```mermaid
flowchart LR
    G[Gmail] -- watch --> P[Google Pub/Sub]
    P -- push OIDC --> R[Cloud Run · FastAPI]
    S[Cloud Scheduler] -- renovar watch · resumen 8:00 · sync 3 h --> R
    R -- Gmail API: leer · etiquetar · enviar --> G
    R -- Haiku 5.5: análisis --> A[Claude API]
    R -- Sonnet 5.5: CV adaptado --> A
    R <--> D[(PostgreSQL · Neon)]
    U[Navegador] -- dashboard --> R
```

**Stack:** Python 3.12 · FastAPI · SQLAlchemy · Jinja2 · Gmail API · Google Cloud Run / Pub/Sub / Scheduler /
Secret Manager · Neon PostgreSQL · Claude API (Anthropic SDK) · ReportLab (PDF) · pytest (57 pruebas).

---

## Pruébalo en 1 minuto (sin Gmail ni IA)

```bash
git clone https://github.com/aleksander341985/ai-job-hunter.git && cd ai-job-hunter
pip install -r requirements.txt
DATABASE_URL=sqlite:///data/demo.db python scripts/seed_demo.py
DATABASE_URL=sqlite:///data/demo.db ANTHROPIC_API_KEY=demo DISABLE_AUTO_RESUME=true uvicorn app.main:app --port 8080
```
Abre <http://localhost:8080>: verás el dashboard con datos de demostración.

## Usarlo con tu Gmail

### 1. Personaliza tu perfil y tu CV
```bash
cp config/profile.example.yaml config/profile.yaml   # tu perfil, puestos objetivo, sueldo y pesos
cp config/cv_base.example.yaml config/cv_base.yaml   # tu CV (español e inglés), base del CV adaptado
```
Ambos archivos están en `.gitignore`: tus datos nunca se suben al repositorio.

### 2. Despliega en Google Cloud (unos 30 minutos, todo desde el navegador)
1. **Neon** (<https://neon.tech>): crea un proyecto en *AWS US East (Ohio)* y copia la *connection string*
   con *Connection pooling* desactivado.
2. **Anthropic** (<https://console.anthropic.com>): crea una clave de API y carga saldo.
3. **Google Cloud** (<https://console.cloud.google.com>): crea un proyecto y vincula una cuenta de facturación.
   En *Google Auth Platform*, configura la pantalla de consentimiento (*Externo*) y crea un cliente OAuth de tipo
   **Aplicación web**. Descarga su JSON.
4. En **Cloud Shell** (`>_`), sube el JSON del cliente OAuth y ejecuta:
   ```bash
   git clone https://github.com/aleksander341985/ai-job-hunter.git && cd ai-job-hunter && mkdir -p secrets
   mv ~/client_secret_*.json secrets/client_secret_web.json
   # sube también tus config/profile.yaml y config/cv_base.yaml
   gcloud config set project TU-PROYECTO
   read -rp "Neon: " DATABASE_URL && export DATABASE_URL
   read -rp "Clave sk-ant: " ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
   read -rp "Contraseña del dashboard: " DASHBOARD_PASSWORD && export DASHBOARD_PASSWORD
   bash deploy/setup_gcp.sh
   ```
   El script habilita las APIs y guarda los secretos en Secret Manager. Despliega Cloud Run (cobro por uso), crea
   Pub/Sub con suscripción *push* autenticada y programa las tareas: renovación diaria del *watch*, resumen de las
   8:00 y sincronización de respaldo.
5. Agrega `https://TU-URL/oauth/callback` como URI de redirección del cliente OAuth. En *Información de la marca*,
   pon la URL como página principal y `https://TU-URL/privacidad` como política de privacidad, y **publica la app**
   (si queda en modo *Prueba*, Google desconecta Gmail cada 7 días).
6. Abre el dashboard y pulsa **Conectar Gmail**. Se activa el tiempo real y empieza el análisis de los últimos 60 días.

Para actualizar después: `bash deploy/redeploy.sh` (también elimina versiones antiguas de Cloud Run).

### Alternativa: en tu PC
```bash
cp .env.example .env                                 # completa las variables
python scripts/authorize.py                          # requiere un cliente OAuth «App de escritorio»
python scripts/cli.py backfill --days 60 --dry-run   # simulación sin tocar Gmail
uvicorn app.main:app --port 8080
```

## Qué hace con cada correo

| Situación | Etiqueta en Gmail |
|---|---|
| Al menos una oferta alcanza el umbral (≥ 70) o coincide con un puesto objetivo | **Pendiente revisión** |
| Ninguna oferta es de Tecnología o atractiva para tu perfil | **Para eliminar** |
| Proceso en curso: confirmación de postulación, pruebas, cuestionario, entrevista | **En proceso** |
| Rechazo o cierre ("Gracias por participar", "continuaremos con otros candidatos") | **Histórico** |
| Correos personales o que no vienen de portales de empleo | No se tocan |

## Estructura

```
app/
  portals.py       20+ portales conocidos + autodescubrimiento (incluye plataformas compartidas como jobs2web)
  rules.py         motor de reglas: títulos, nivel, sueldo, modalidad, extracción sin IA, rechazos
  ai_analyzer.py   análisis de correos con Claude (salida estructurada + modo JSON de respaldo)
  scoring.py       puntaje 0–100 con pesos configurables y redistribución de datos faltantes
  pipeline.py      flujo completo: deduplicación, etiquetas, alertas, candado compartido, tramos por tiempo
  cv.py            CV adaptado: propuesta de la IA + verificación anti-invención + PDF (ReportLab)
  gmail_client.py  Gmail API: lectura, etiquetas, envío, watch, historial, OAuth
  digest.py        resumen diario y alertas inmediatas
  main.py          dashboard + /pubsub/push + /tasks/* + /oauth/*
config/*.example.yaml  perfil y CV de ejemplo (candidata ficticia)
deploy/                setup_gcp.sh (instalación) y redeploy.sh (actualización)
scripts/               cli.py, authorize.py, seed_demo.py (datos de demostración)
tests/                 57 pruebas (SQLite y PostgreSQL)
```

## Pruebas
```bash
python -m pytest -q                                   # SQLite
TEST_DATABASE_URL=postgresql://… python -m pytest -q  # PostgreSQL
```

## Privacidad
Solo se analizan correos de portales de empleo; los demás no se leen ni se almacenan. La app no borra correos.
Los datos personales (perfil, CV, tokens y claves) quedan fuera del repositorio y, en la nube, en Secret Manager.
Ver [`/privacidad`](app/templates/privacy.html).

## Licencia
[MIT](LICENSE). Úsalo, adáptalo a tu perfil y compártelo con quien esté buscando trabajo.
