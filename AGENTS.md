# SuperRadar

SuperRadar es el periódico digital personal de Superuser1. El destino de producción es un Synology DS224+ con DSM y Container Manager, accesible de forma privada. La primera base de código de este espacio reconstruye la versión 0.1 a partir de las decisiones del [chat compartido](https://chatgpt.com/share/6b1db488-4be8-83eb-be32-7d5c58b74560). La descarga original de ese chat no estaba disponible.

## Identidad y experiencia

- Estética editorial minimalista inspirada en Ubuntu, GNOME y Linux moderno. Usa Ubuntu y Ubuntu Mono servidas desde el propio contenedor, con sus licencias.
- Usa una taza de café pixelada a la izquierda de la marca y VT323 servida localmente solo para el nombre SuperRadar. Mantén los paneles de bordes rectos y la navegación en Ubuntu Mono.
- Mantén el naranja #FF7900, negro grafito #111318, gris carbón #20242B y blanco frío #F4F5F7. Sigue el tema del sistema por defecto y permite elegir claro u oscuro desde la cabecera. Guarda la elección en el navegador.
- Prioriza escritorio en macOS, con navegación táctil, una columna de lectura y adaptación completa a iPhone. Mantén una edición finita, sin publicidad propia, seguimiento comercial ni desplazamiento infinito.
- Conserva la lectura integrada, la biblioteca, el historial y la explicación de relevancia. El lector conserva la posición y ofrece el texto facilitado por la fuente, identificado como extracto cuando corresponda.

## Perfil editorial

| Temática | Prioridades |
| --- | --- |
| iOS y macOS | Productividad personal y laboral, utilidades, software independiente y de código abierto, alternativas, herramientas de pago que lo merezcan, automatizaciones y atajos. |
| Inteligencia artificial | ChatGPT, Claude, Gemini, agentes, automatización doméstica y laboral, proyectos Docker y NAS, herramientas gratuitas, casos de uso y modelos locales. |
| Bitcoin | Seguridad, evolución de la red, adopción, reservas, minería, autocustodia, Lightning, regulación y debates relevantes. Excluye predicciones especulativas y análisis de precio rutinarios. |
| Fiscalidad y economía española | IRPF, alquiler y propietarios, inversiones, criptoactivos, autónomos, deducciones y normativa catalana. Añade datos y decisiones macroeconómicas de alcance nacional. Prioriza documentos oficiales. |
| Sector asegurador | Legislación, mediación, Adeslas, SegurCaixa, coberturas, primas, productos, movimientos del sector y resoluciones. Prioriza fuentes oficiales para cambios normativos. |
| Energía nuclear | Reactores, SMR, uranio, ETF NUKE y NUKL, empresas, innovación y decisiones energéticas relevantes. |
| Computación cuántica | Rigetti, competidores, avances contrastados, resultados, aplicaciones comerciales, criptografía poscuántica y seguridad de Bitcoin. |
| Synology | Photos, Drive, Calendar, DSM, seguridad, Container Manager y mejoras prácticas para el DS224+. |

- Busca cada tres horas. Publica a partir de las 06:00, hora de Europe/Madrid. Objetivo inicial de 5 a 10 destacadas únicas por día y ventana de actualidad de siete días. Durante el día añade al final de cada bloque los nuevos candidatos hasta el máximo configurado. «También de interés» recoge inicialmente hasta ocho candidatos de al menos 74 puntos que queden por debajo del umbral editorial. Cada bloque tiene su propio cupo. Acepta ediciones más cortas cuando falten candidatos que merezcan publicarse.
- En el canal general de la OIEA, exige que el titular identifique un hito de una central o reactor, una decisión de licencia, un incidente con consecuencias concretas o una norma o guía que cambie cómo se gestiona la seguridad. Los cursos, visitas de seguimiento y partes genéricos quedan fuera de la selección.
- Muestra los movimientos de mercado de al menos ±5 % aparte de la selección editorial. Usa Bitcoin/USD en las últimas 24 horas y acciones de IA frente al cierre anterior. Identifica proveedor y fecha, y descarta cotizaciones antiguas.
- Conserva el umbral inicial de 80/100 y los pesos de partida. Afinidad 30 %, impacto 25 %, fiabilidad 20 %, utilidad 15 %, repercusión 5 % y actualidad 5 %. La repercusión queda neutral hasta disponer de una señal fiable. Distingue opiniones y rumores mediante señales explícitas. La puntuación estima interés editorial.
- Reserva el 20 % a descubrimientos relacionados en cada bloque. Redondea al entero más cercano según su tamaño. Con diez piezas y oferta suficiente, elige dos descubrimientos. Si falta oferta para ese cupo, rellena los huecos por mérito editorial. Aplica el umbral correspondiente a cada bloque y limita cada uno a una pieza de energía nuclear y tres por cada otra temática. Distribuye las noticias entre varios medios.
- Aprende localmente de las valoraciones, guardados y lecturas para ajustar temas, palabras y fuentes. Los eventos son idempotentes, decaen con el tiempo y tienen efecto acotado. Una valoración de baja calidad afecta la fuente. Bloquear una fuente la excluye de futuras búsquedas y de la edición. Permite desactivar o restablecer el aprendizaje y editar intereses.
- Distingue las coincidencias en el titular de las menciones secundarias en el extracto. Prioriza decisiones, correcciones, plazos y resultados concretos. Vuelve a puntuar los candidatos pendientes justo antes de publicar, usando los intereses vigentes y la antigüedad real. Al completar la edición, penaliza la repetición de temas, medios y titulares parecidos, y conserva el cupo de descubrimiento.
- Usa variantes de palabras por temática y exige indicios fiscales en los titulares de BOE y Agencia Tributaria. Usa la lista de vigilancia como refuerzo acotado cuando hay un hecho concreto. Permite revisar y valorar candidatos cercanos al umbral desde Ajustes.
- Integra la macroeconomía española en `tax`. Acepta los informes principales del Banco de España y titulares de Europa Press que acrediten datos nacionales del INE o decisiones sobre los Presupuestos Generales del Estado. Publica como máximo una de estas noticias al día, entre las destacadas y con el umbral vigente.
- Muestra los avisos recientes de seguridad de Synology y Bitcoin Core cuando la fuente oficial identifica una corrección o un aviso aplicable. Reutiliza el escaneo periódico y muestra los avisos aparte de la edición diaria.
- En Apple, distingue versiones estables del canal oficial de iOS y macOS y reseñas de apps con un uso concreto. Favorece fuentes en castellano y traduce las reseñas en inglés de MacStories. Las promociones y los rumores no sustituyen los análisis prácticos.
- Consulta las notas oficiales de Synology Photos y Drive Server para DS224+ con DSM 7 y tradúcelas localmente. Conserva la fecha de la versión y omite las retiradas y las versiones de prueba. En guías mixtas, exige identificar Synology o una preferencia específica del usuario y distingue Google Photos y Google Drive de los paquetes de Synology.
- Prefiere fuentes en castellano y oficiales extranjeras traducidas localmente a castellano. Incluye también los medios en inglés que el propietario haya elegido y el catálogo marque para traducción. Documenta el alcance real de cada canal RSS o Atom verificado. Mantén desactivadas las notificaciones externas y evita servicios de pago.

## Decisiones técnicas y validación

- Python, Flask, Waitress y SQLite en un solo contenedor. Archivos estáticos y tipografías locales. Sin servicios externos de análisis ni base de datos separada.
- La traducción inglés → castellano usa un paquete de Argos con checksum fijado, inferencia CPU en CTranslate2 y SentencePiece, un hilo y un subproceso por lote. Conserva cada artículo terminado incluso cuando se agota el tiempo del lote. El traductor se libera tras cada escaneo. La imagen se puede construir sin él con ENABLE_TRANSLATION=0.
- Usa un volumen persistente para datos, puerto 8787, usuario no privilegiado, sistema de archivos raíz de solo lectura y 1 GiB de RAM. Usa cpu_shares 256 en Container Manager como prioridad relativa de CPU. Valida en linux/amd64 y distingue esa prueba de una instalación en el DS224+.
- Omite `pids_limit` del Compose de Synology para admitir instalaciones de DSM sin el controlador de cgroups `pids`.
- Retención inicial de 90 días con presupuesto blando de 1 GB para la base, limpieza activada y protección de guardados y de la edición vigente. Publica con los candidatos disponibles antes de aplicar el presupuesto. Conserva los datos al reconstruir o reiniciar.
- Normaliza enlaces y agrupa títulos similares dentro de la ventana editorial. Entre versiones de una misma noticia, prefiere la versión original en castellano si supera el umbral y queda como máximo a ocho puntos de la versión traducida. Conserva los enlaces a las otras versiones disponibles en el lector.
- Abre directamente con `RADAR_AUTH_ENABLED=0` por defecto. Reserva el acceso directo a redes privadas de confianza y permite enumerar direcciones exactas con `RADAR_TRUSTED_HOSTS`. Mantén las credenciales fuera del código, protege las solicitudes POST con CSRF, renderiza el contenido remoto como texto y desactiva la expansión de entidades XML.
- Aísla las cotizaciones de la ingesta editorial. Si un escaneo falla, espera al menos 15 minutos antes de reintentarlo y usa los candidatos almacenados para publicar. Verifica las fuentes nuevas con sus fechas y enlaces reales.
- Ejecuta las pruebas del motor, la seguridad, la interfaz y la construcción de Docker antes de cambiar el comportamiento. No elimines funcionalidades sin consultar al propietario.

- Genera el ZIP de distribución solo cuando el propietario lo pida expresamente.
