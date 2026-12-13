# SuperRadar 0.1.2

Periódico personal para Synology DS224+, con ocho temáticas, edición diaria, aprendizaje local, lectura integrada y biblioteca. [Decisiones de proyecto](AGENTS.md).

## Instalar en Synology

El Compose usa `cpu_shares: 256` para priorizar SuperRadar durante la contención de CPU en Container Manager.

1. Descomprime la carpeta `SuperRadar` en la carpeta compartida `docker` del NAS. Instala **Container Manager** desde el Centro de paquetes si aún no lo tienes.
2. En la carpeta del proyecto, copia `.env.example` a `.env`. Pon `RADAR_BIND` en la IP LAN fija de tu NAS para acceder directamente desde el Mac o iPhone. El valor predeterminado `127.0.0.1` permite conectarlo a un proxy inverso local sin exponer el servicio en la red. Puedes fijar una contraseña robusta con `RADAR_PASSWORD`.
3. En **Container Manager → Proyecto → Crear**, elige la carpeta y el archivo `docker-compose.yml`, y construye e inicia el proyecto. Por SSH, el equivalente en esa carpeta es `docker compose up -d --build`.
4. Si no fijaste una contraseña, el primer arranque genera una. Se lee localmente con `docker compose exec superradar cat /app/data/access.txt`. El usuario predeterminado es `radar`.
5. Si configuraste la IP LAN, accede desde Safari a `http://IP-LAN-DEL-NAS:8787`. Usa un proxy inverso HTTPS de DSM y `RADAR_SECURE_COOKIE=1` si tienes TLS, y mantén 8787 sin redirección de puertos en el router. En iPhone puedes añadir la página a la pantalla de inicio desde el menú Compartir de Safari.

Compose crea el volumen `radar-data`. Para actualizar, conserva el proyecto y vuelve a construirlo. Evita la opción de eliminación de volúmenes durante una actualización. La base permite usar la copia en línea de SQLite o respaldar todo el volumen con el servicio detenido.

### Entrar directamente desde la red privada

Añade `RADAR_AUTH_ENABLED=0` al `.env` que usa tu instalación y ejecuta el script de actualización. Quien pueda abrir la dirección de SuperRadar podrá acceder a la edición, la biblioteca y los ajustes. Usa esta opción dentro de una red privada de confianza. Cambia el valor a `1` para volver a pedir usuario y contraseña.

## Cómo funciona

**Mi edición** muestra las noticias pendientes del día. Usa **Marcar como leído y volver** al final de la lectura. Puedes incluir las leídas en cualquier momento y consultarlas en **Historial**.

En **Mi edición**, los movimientos de mercado aparecen a partir de ±5 %. Bitcoin se compara con las últimas 24 horas usando CoinGecko. Nvidia (NVDA), AMD, Microsoft (MSFT), Alphabet (GOOGL), Broadcom (AVGO) y Palantir (PLTR) se comparan con el cierre anterior usando Nasdaq. Los avisos se comprueban en cada escaneo y muestran la fecha del dato.

BeInCrypto en Español entra en Bitcoin con el mismo filtro que Bitfinanzas, CriptoNoticias y Cointelegraph. Para elEconomista.es, el catálogo consulta titulares de Bitcoin e IA vía Google Noticias y verifica el dominio del medio. El lector enlaza la publicación desde el agregador.

- Hace un primer escaneo al arrancar y vuelve a consultar las fuentes cada tres horas. Después de las 06:00, hora peninsular española, fija una edición cuando hay candidatos elegibles. La sección **Ajustes → Fuentes** indica el resultado de cada conexión y permite solicitar un escaneo.
- El lector utiliza el texto entregado por RSS o Atom, con enlace a la publicación original. Las traducciones se generan en CPU dentro del contenedor. La instalación del modelo requiere Internet al construir la imagen. Puedes usar `ENABLE_TRANSLATION=0` y desactivar las fuentes oficiales extranjeras en Ajustes si quieres la imagen reducida.
- Los ajustes de umbral, intervalo, retención, presupuesto, aprendizaje, temas, palabras y bloqueos se guardan en SQLite. El presupuesto de almacenamiento se aplica a los datos editoriales. Las publicaciones de la biblioteca se protegen aunque superen ese presupuesto.
- El catálogo lee RSS y Atom, incluidas las publicaciones del canal oficial de OpenAI en YouTube. Se pueden añadir otros canales editando `config/sources.json` con su identificador de canal. Esta conexión usa feeds públicos gratuitos y enlaces directos a los vídeos.
- Las suscripciones de la cuenta de YouTube requieren autorización de Google. El catálogo añade canales temáticos de iPhone, Mac y MacBook y prioriza cobertura de lanzamientos, análisis, rendimiento y soporte.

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

- Los 23 canales devolvieron entradas procesables en el escaneo de prueba. La edición resultante publicó 6 artículos, con 1 descubrimiento, y el traductor local procesó 12 candidatos.
- Pasaron 7 pruebas automatizadas de selección, aprendizaje, deduplicación, autenticación, CSRF, XML y protección de guardados. La auditoría de las dependencias de Python no devolvió vulnerabilidades conocidas.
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

La primera actualización usa la carpeta clonada como contexto para Docker. Conserva la carpeta original para el `.env` y usa el script para las actualizaciones siguientes. El volumen se conserva al mantener el mismo nombre de proyecto. El script valida Compose y termina la construcción antes de reemplazar el contenedor. La recreación puede producir un corte breve.
