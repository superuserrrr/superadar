# SuperRadar

Periódico personal para Synology DS224+, con ocho temáticas, edición diaria, aprendizaje local, lectura integrada y biblioteca. [Versión](VERSION) · [Decisiones de proyecto](AGENTS.md).

## Instalar en Synology

El Compose usa `cpu_shares: 256` para priorizar SuperRadar durante la contención de CPU en Container Manager.

1. Descomprime la carpeta `SuperRadar` en la carpeta compartida `docker` del NAS. Instala **Container Manager** desde el Centro de paquetes si aún no lo tienes.
2. En la carpeta del proyecto, copia `.env.example` a `.env`. Pon `RADAR_BIND` en la IP LAN fija de tu NAS para acceder desde el Mac o iPhone. El valor predeterminado `127.0.0.1` permite usar un proxy inverso local.
3. En **Container Manager → Proyecto → Crear**, elige la carpeta y el archivo `docker-compose.yml`, y construye e inicia el proyecto.
4. Si configuraste la IP LAN, accede desde Safari a `http://IP-LAN-DEL-NAS:8787`. Usa el acceso directo dentro de la red privada y mantén el puerto sin redirección en el router. Si tienes un proxy HTTPS en DSM, puedes activar `RADAR_SECURE_COOKIE=1`. En iPhone puedes añadir la página a la pantalla de inicio desde el menú Compartir de Safari.

Compose crea el volumen `radar-data`. Para actualizar, conserva el proyecto y vuelve a construirlo. Evita la opción de eliminación de volúmenes durante una actualización. La base permite usar la copia en línea de SQLite o respaldar todo el volumen con el servicio detenido.

### Actualizar con una imagen importada

El TAR de SuperRadar 0.1.11 incluye todas las capas y el modelo de traducción local. Puedes importarlo en una instalación nueva o en un proyecto existente. [Descarga para Synology](https://github.com/superuserrrr/superadar/releases/tag/v0.1.11)

1. Importa el archivo de imagen en **Container Manager → Imagen → Añadir desde archivo**.
2. En el YAML de tu proyecto existente, sustituye el bloque `build:` por `image: superradar:<versión>`, usando la etiqueta importada. Conserva el nombre del proyecto, la configuración de red y el volumen `radar-data:/app/data`.
3. Aplica la configuración desde Container Manager y comprueba la versión en el pie de página. Para entrar directamente, usa `RADAR_AUTH_ENABLED: "0"` en el entorno del contenedor.

Si Container Manager avisa de que el kernel carece de soporte para el límite de PIDs, elimina la línea `pids_limit` del servicio `superradar` en el YAML de ese mismo proyecto y aplica el cambio.

### Entrar directamente desde la red privada

SuperRadar abre sin contraseña con `RADAR_AUTH_ENABLED=0`, su valor predeterminado. Si un proyecto existente especifica `RADAR_AUTH_ENABLED=1` en Compose o en `.env`, cambia ese valor a `0` y recrea el contenedor desde el mismo proyecto en Container Manager. Quien pueda abrir la dirección podrá acceder a la edición, la biblioteca y los ajustes.

Puedes limitar las direcciones con `RADAR_TRUSTED_HOSTS=192.168.1.10,nas.local` en `.env`. Usa tus IPv4 y nombres exactos, separados por comas, sin protocolo ni puerto. Si usas un YAML con `image:`, añade `RADAR_TRUSTED_HOSTS` en `environment` de Container Manager. El control de salud acepta la dirección local del contenedor. Mantén el servicio en tu red privada.

El modo opcional con `RADAR_AUTH_ENABLED=1` usa el usuario `radar` y la contraseña de `RADAR_PASSWORD` o la que genera en `/app/data/access.txt`.

## Cómo funciona

Elige **Claro**, **Oscuro** o **Sistema** en el selector **Tema** de la barra superior. SuperRadar recuerda tu elección en cada navegador.

**Mi edición** muestra las noticias pendientes del día y su recuento por temática. Usa **Marcar como leído y volver** al final de la lectura. Puedes incluir las leídas en cualquier momento y consultarlas en **Historial**. El lector recuerda el tamaño de letra en el navegador y su enlace de vuelta recupera el filtro desde el que abriste la publicación.

En **Mi edición**, los movimientos de mercado aparecen a partir de ±5 %. Bitcoin se compara con las últimas 24 horas usando CoinGecko. Nvidia (NVDA), AMD, Microsoft (MSFT), Alphabet (GOOGL), Broadcom (AVGO) y Palantir (PLTR) se comparan con el cierre anterior usando Nasdaq. Los avisos se comprueban en cada escaneo y muestran la fecha del dato.

BeInCrypto en Español entra en Bitcoin con el mismo filtro que Bitfinanzas, CriptoNoticias y Cointelegraph. Para elEconomista.es, el catálogo consulta titulares de Bitcoin e IA vía Google Noticias y verifica el dominio del medio. El lector enlaza la publicación desde el agregador. En **Fiscalidad y economía española**, el catálogo filtra las novedades fiscales de la Agencia Tributaria y del BOE y aplica un criterio específico a la macroeconomía.

- Del Banco de España selecciona las proyecciones trimestrales sobre España y el Informe de Estabilidad Financiera. Su RSS facilita la fecha, el titular y el enlace al informe original. [Banco de España · Publicaciones](https://www.bde.es/wbe/es/inicio/rss/rss-estudios-publicaciones/)
- De Europa Press selecciona avances del IPC de especial magnitud o de cierre de año, PIB y EPA trimestrales con cifras atribuidas al INE, y decisiones confirmadas sobre los Presupuestos Generales del Estado. El RSS da acceso al titular, extracto y enlace. Ambas fuentes son públicas y se consultan sin claves. La edición admite como máximo una destacada macroeconómica al día. [Europa Press · Macroeconomía](https://www.europapress.es/rss/rss.aspx?ch=338)

- Hace un primer escaneo al arrancar y vuelve a consultar las fuentes cada tres horas. A partir de las 06:00, hora peninsular española, publica la edición con los candidatos elegibles. Durante el mismo día puede sumar noticias nuevas hasta el máximo configurado. Debajo de las destacadas, **También de interés** muestra por defecto hasta ocho noticias de al menos 74 puntos que quedan por debajo del umbral editorial. Puedes ajustar su cupo en **Ajustes**.
- Si falla un escaneo, espera 15 minutos antes de reintentarlo y puede publicar con los candidatos almacenados. En **Ajustes → Fuentes** puedes ver el resultado de las conexiones, el recuento de candidatos del último escaneo y solicitar otro.
- Los avisos oficiales recientes de seguridad de Synology y Bitcoin Core aparecen en la portada en el siguiente escaneo. Las noticias de la edición y las cotizaciones se procesan por separado.
- En **Ajustes → Mi algoritmo → Ver noticias descartadas cerca del umbral** puedes revisar la puntuación y valorar las candidatas de los últimos siete días. Pulsa de nuevo una valoración activa para retirarla.
- El lector utiliza el texto entregado por RSS o Atom, con enlace a la publicación original. La opción **Fuentes en inglés traducidas** de Ajustes incluye los medios seleccionados y las fuentes oficiales. Traduce el titular, el extracto y hasta 3500 caracteres de texto en CPU dentro del contenedor. Si el traductor se interrumpe, conserva los artículos ya traducidos y muestra el estado en Fuentes. La instalación del modelo requiere Internet al construir la imagen. Puedes usar `ENABLE_TRANSLATION=0` y desactivar esta opción en Ajustes si quieres la imagen reducida.
- Los ajustes de umbral, intervalo, retención, presupuesto, aprendizaje, temas, palabras y bloqueos se guardan en SQLite. El presupuesto de almacenamiento protege primero los guardados y la edición vigente.
- El catálogo lee RSS y Atom, incluidas las publicaciones del canal oficial de OpenAI en YouTube. Se pueden añadir otros canales editando `config/sources.json` con su identificador de canal. Esta conexión usa feeds públicos gratuitos y enlaces directos a los vídeos.
- Las suscripciones de la cuenta de YouTube requieren autorización de Google. El catálogo añade canales temáticos de iPhone, Mac y MacBook y prioriza cobertura de lanzamientos, análisis, rendimiento y soporte.
- iPadizate se consulta a través de la sección de tecnología de El Nacional, con un filtro específico para Apple. El antiguo dominio de Macworld España redirige a la edición internacional, que se traduce en el NAS.
- En **iOS y macOS**, el canal oficial de versiones de Apple aporta lanzamientos estables para iPhone y Mac. Las betas y candidatos a versión final quedan fuera de ese canal. [Apple Developer · Versiones](https://developer.apple.com/news/releases/rss/releases.rss)
- Las secciones de apps de Applesfera y las reseñas de MacStories aportan análisis y recomendaciones de aplicaciones. El filtro pide un uso concreto o una selección editorial para iPhone o Mac y excluye promociones. Las reseñas de MacStories se traducen en el NAS. [Apps para iPhone](https://www.applesfera.com/categoria/aplicaciones-ios/rss2.xml) · [Apps para Mac](https://www.applesfera.com/categoria/aplicaciones-os-x-1/rss2.xml) · [MacStories](https://www.macstories.net/category/reviews/feed/)
- En **Synology**, las notas oficiales de Photos y Drive Server consultan el DS224+ en la serie DSM 7 y enlazan directamente a cada versión. Se considera la última versión estable de cada paquete con su fecha de publicación original. El texto se traduce localmente. [Synology Photos](https://www.synology.com/es-es/releaseNote/SynologyPhotos?model=DS224%2B&os=DSM&version=7_x_series) · [Synology Drive Server](https://www.synology.com/es-es/releaseNote/SynologyDrive?model=DS224%2B&os=DSM&version=7_x_series)
- RedesZone aporta guías prácticas en castellano cuando el titular identifica Synology o DSM y una operación como sincronizar, restaurar o configurar. [RedesZone](https://www.redeszone.net/feed/noticias/redes/)

### Aprendizaje adaptativo

- El aprendizaje se agrupa por temática y subtema; reconoce equivalencias conocidas en castellano e inglés (p. ej., Docker y Container Manager). La lectura es una señal ligera (+0,25), guardar aporta +4, «Más como esta» +8 y «Menos» −8. La mala calidad penaliza la fiabilidad de la fuente, no el interés temático.
- La fuerza de cada señal se reduce a la mitad cada 60 días y queda fuera tras 180 días. Las lecturas acumuladas tienen un límite de peso y la afinidad positiva de cada subtema gana fuerza con valoraciones o guardados de artículos distintos. El cupo de descubrimiento prioriza subtemas reconocibles y fuentes de exploración, con el umbral editorial de cada bloque.
- En **Ajustes → Aprendizaje** puedes ver el peso de los subtemas, ignorarlos y recuperarlos. Un interés se puede probar con titulares nuevos cuando lo has señalado en al menos tres artículos distintos de los últimos 60 días mediante **Interesa** o **Guardar**. La prueba aplica el filtro editorial y el catálogo de su temática. Puedes añadir el subtema a tus palabras clave desde las sugerencias.
- **Ajustes → Aprendizaje** muestra las acciones vigentes de los últimos siete días naturales, con recuentos por fecha y tipo. Las cifras de edición comparan las noticias publicadas en dos periodos de siete días, a partir de sus lecturas, guardados, valoraciones y plazas de descubrimiento. Las pestañas **Edición**, **Temáticas** y **Fuentes** agrupan sus propios controles.
- No hay servicios nuevos ni cambios en el volumen. Las tablas e índices adicionales son compatibles con SQLite y se crean al arrancar. Se recalculan preferencias a partir de los eventos anteriores; los artículos ya publicados mantienen su edición. Antes de actualizar, realiza una copia consistente de la base (copia SQLite o copia del volumen con el servicio detenido) y conserva la imagen anterior para revertir. No elimines el volumen.

### Consultar Reddit

Abre **Ajustes → Fuentes → Ver comunidades de Reddit**. La vista consulta comunidades públicas en directo y muestra enlaces. Las publicaciones de Reddit se mantienen fuera del almacenamiento local, la edición diaria y la biblioteca.

Una vez que Reddit apruebe tu aplicación confidencial para acceso de solo lectura y admita el flujo OAuth `client_credentials`, configura `RADAR_REDDIT_CLIENT_ID`, `RADAR_REDDIT_CLIENT_SECRET`, `RADAR_REDDIT_USER_AGENT` y `RADAR_REDDIT_COMMUNITIES` en el `.env` privado del NAS. Usa nombres de comunidades separados por comas, sin `r/`, y el agente de usuario de tu aplicación. Ejecuta el script de actualización para aplicar estos valores. [Requisitos de acceso de Reddit](https://support.reddithelp.com/hc/en-us/articles/16160319875092-Reddit-Data-API-Wiki)

## Desarrollo y comprobaciones

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
python app.py
```

El servidor de desarrollo también usa el puerto 8787 y la carpeta `data/`. Para añadir la traducción en local, instala `requirements-translation.txt` y ejecuta `python install_model.py data/model`. El catálogo de fuentes está en [config/sources.json](config/sources.json) y el perfil base en [config/editorial.json](config/editorial.json).

## Validación de esta versión

- El conjunto de pruebas cubre selección, aprendizaje, deduplicación, modo de acceso directo y opcional con contraseña, CSRF, XML, reintentos, avisos y protección de la edición y la biblioteca.
- El contenedor arrancó en Docker `linux/amd64`, con UID 10001 y un límite configurado de 1 GiB. La biblioteca y la sesión persistieron tras un reinicio. El traductor también se comprobó con la ruta de CPU genérica en Cloud. Falta medir el consumo y validar el arranque en el DS224+ físico.
- La interfaz se comprobó con Chromium en escritorio, un perfil táctil de iPhone de 390 px y uno de 320 px. La prueba en Safari del dispositivo queda pendiente.

## Actualizar un Synology desde GitHub

Este procedimiento conserva el proyecto y sus datos. Usa SSH desde la red local y una clave de despliegue de GitHub de **solo lectura** para el NAS. Ejecuta los pasos con la misma cuenta del NAS que ejecutará la actualización y que ya pueda usar Docker Compose.

1. Comprueba que `git --version` y `docker compose version` funcionan. Usa `docker compose ls` para localizar el nombre exacto de tu proyecto actual. Conserva su archivo `.env` y haz una copia de seguridad del volumen `radar-data`. Si tu instalación original tenía ajustes puestos en DSM, pon los mismos valores en ese `.env`, incluidos puerto, IP y contraseña si la configuraste allí. Si la contraseña se generó en el volumen, deja `RADAR_PASSWORD` vacío.
2. En la terminal del NAS, genera una clave para el repositorio. Usa un archivo nuevo si ya existe el indicado.

   ```sh
   mkdir -p "$HOME/.ssh"
   chmod 700 "$HOME/.ssh"
   ssh-keygen -t ed25519 -f "$HOME/.ssh/superadar_github"
   cat "$HOME/.ssh/superadar_github.pub"
   ```

3. Añade únicamente la clave pública en **Settings → Deploy keys → Add deploy key** del repositorio. Deja **Allow write access** desmarcado. Si vas a usar el Programador de tareas, la clave necesita un agente SSH disponible para esa cuenta o una clave dedicada sin frase de paso, protegida por los permisos de archivo. Antes de aceptar el host en la primera conexión, compara su huella con la publicada por GitHub. [Huellas SSH de GitHub](https://docs.github.com/es/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)
4. Clona el repositorio en una carpeta nueva. Ajusta `/volume1/docker` si la carpeta compartida está en otro volumen.

   ```sh
   git -c core.sshCommand="ssh -o IdentitiesOnly=yes -i $HOME/.ssh/superadar_github" \
     clone --branch main git@github.com:superuserrrr/superadar.git /volume1/docker/superadar-git
   cd /volume1/docker/superadar-git
   git config core.sshCommand "ssh -o IdentitiesOnly=yes -i $HOME/.ssh/superadar_github"
   ```

5. Haz una primera actualización. Sustituye `superradar` y la ruta al `.env` por los que usa tu instalación actual.

   ```sh
   /bin/sh /volume1/docker/superadar-git/scripts/actualizar-synology.sh \
     superradar /volume1/docker/superradar/.env
   ```

6. Comprueba la edición y la biblioteca desde el navegador. Luego puedes poner ese mismo comando en **DSM → Panel de control → Programador de tareas → Crear → Tarea programada → Script definido por el usuario**. Por ejemplo, ejecútalo una vez al día con la misma cuenta. Se reconstruye al detectar una revisión nueva, un cambio en el archivo `.env` o una actualización pendiente de verificar.

La primera actualización usa la carpeta clonada como contexto para Docker. Conserva la carpeta original para el `.env` y usa el script para las actualizaciones siguientes. El script valida Compose y termina la construcción antes de reemplazar el contenedor. Si el contenedor nuevo falla al arrancar o no responde al control de salud, intenta arrancar y verificar la imagen anterior del mismo proyecto usando su volumen. Una revisión fallida se vuelve a intentar al subir una nueva revisión, actualizar el `.env` o retirar el marcador `.git/synology-failed-NOMBRE_DEL_PROYECTO` tras revisar los registros. La recreación puede producir un corte breve.
