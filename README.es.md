<h1 align="center">WaybackPro</h1>
<p align="center">Recupera tweets, fotos y videos de Wayback Machine y consúltalos sin conexión.</p>
<p align="center"><a href="README.md">English</a> | <strong>Español</strong></p>
<p align="center">
  <a href="https://pypi.org/project/waybackpro/"><img src="https://img.shields.io/pypi/v/waybackpro?style=flat&amp;color=2563a8" alt="PyPI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.9%2B-2563a8?style=flat" alt="Python 3.9+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-475569?style=flat" alt="Licencia MIT"></a>
  <a href="https://github.com/Hydza/WaybackPro/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/Hydza/WaybackPro/tests.yml?branch=main&amp;label=tests&amp;style=flat" alt="Pruebas"></a>
</p>

![Galería sin conexión con un tweet, sus fotos, buscador y filtro por año](docs/img/gallery-tweets-es.jpg)

## Qué incluye

- **Búsqueda de capturas.** Consulta el índice CDX de Wayback Machine por cuenta y fechas, usa TimeMap si falla CDX y revisa perfiles y cronologías archivados. También acepta un tweet o una lista de enlaces.
- **Cambios de usuario y reposts.** Identifica cuentas que cambiaron de nombre por el ID del autor y busca archivos faltantes en la publicación original de un repost.
- **Fotos, videos y GIF.** Prueba distintas capturas y resoluciones. Puedes incluir avatares, portadas y miniaturas, u omitir los servidores de archivos de Twitter.
- **Descargas reanudables.** Cada proyecto guarda la cola y el progreso en SQLite. Puedes reintentar búsquedas incompletas, comprobar tamaños y verificar hashes SHA-256.
- **Archivos locales.** Importa HTML, JSON y archivos multimedia, vuelve a analizar capturas sin conexión, reutiliza archivos de otros proyectos y abre proyectos anteriores con `proyecto.db`.
- **Galería y exportación.** Busca texto, filtra por año, cuenta o tipo de archivo y alterna entre tweets y mosaico en una galería HTML sin conexión. Exporta CSV, JSON y enlaces de captura. La terminal, el menú y la galería están disponibles en español e inglés.

## Instalación

Requiere [Python 3.9 o posterior](https://www.python.org/downloads/). No necesita bibliotecas externas para funcionar.

### PyPI (recomendado)

```sh
pip install waybackpro
```

Para instalar en un entorno aislado, elige entre `pipx install waybackpro` y `uv tool install waybackpro`.

### ZIP portable

Descarga `WaybackPro-<versión>.zip` desde [GitHub Releases](https://github.com/Hydza/WaybackPro/releases/latest) y descomprímelo.

- **Windows** — Haz doble clic en `WAYBACK.bat`.
- **Linux o macOS** — Abre la carpeta extraída en la terminal y ejecuta `sh wayback.sh`.

Ambos abren el menú. Para ejecutar comandos sin instalar el paquete, sustituye `waybackpro` por `python wayback.py` en los ejemplos.

### Desde el código fuente

```sh
git clone https://github.com/Hydza/WaybackPro.git
cd WaybackPro
pip install .
```

Para ejecutar el código directamente, omite la instalación y usa `python wayback.py`.

## Uso rápido

Sustituye `ACCOUNT` por el nombre de usuario sin la arroba. La galería se abre al terminar la descarga.

```sh
waybackpro all -u ACCOUNT --open
```

Pulsa Ctrl+C para detener el proceso y repite el comando para continuar. También puedes limitar la búsqueda por fechas o procesar solo los enlaces de un archivo.

```sh
waybackpro all -u ACCOUNT --from 2019 --to 2021 -p historial
waybackpro all -l enlaces.txt --list-only -p seleccion
```

Para una sola cuenta, la carpeta predeterminada es `archives/ACCOUNT/`. Al copiar la galería, mantén `gallery.html` junto a `media/`. En la misma carpeta encontrarás `tweets.csv`, `tweets.json`, `capture_links.txt` y el informe de elementos pendientes en `missing.txt`.

### Comandos

Ejecuta `waybackpro` para abrir el menú interactivo. En la tabla, `NAME` es el nombre de la carpeta del proyecto.

| Comando | Función |
| --- | --- |
| `waybackpro all -u ACCOUNT --open` | Busca, descarga y abre la galería. |
| `waybackpro search -u ACCOUNT` | Registra capturas sin descargar los tweets. |
| `waybackpro tweets -p NAME` | Descarga tweets pendientes. |
| `waybackpro media -p NAME` | Descarga archivos multimedia pendientes. |
| `waybackpro add ./backup -p NAME` | Importa archivos o carpetas locales. |
| `waybackpro reuse ./archives/other -p NAME` | Recupera archivos de otro proyecto sin conexión. |
| `waybackpro retry -p NAME` | Continúa búsquedas y reintenta descargas fallidas. |
| `waybackpro reanalyze -p NAME` | Busca más archivos en las capturas guardadas sin conexión. |
| `waybackpro verify -p NAME` | Detecta archivos faltantes y cambios de tamaño. |
| `waybackpro gallery -p NAME --open` | Regenera las exportaciones y abre la galería. |
| `waybackpro status -p NAME` | Muestra el progreso. |
| `waybackpro projects` | Lista los proyectos guardados. |

## Opciones avanzadas

Añade las opciones después del comando. Por ejemplo, `waybackpro retry -p NAME --index-only`.

<details>
<summary>Proyecto, idioma y ayuda</summary>

| Opción | Función |
| --- | --- |
| `-p`, `--project`, `--proyecto` | Nombre del proyecto. Para una cuenta se usa su nombre de usuario. |
| `--folder`, `--carpeta` | Carpeta donde se guardan los proyectos. |
| `--lang`, `--idioma` | Usa `en` o `es` para los mensajes y la galería. |
| `--open`, `--abrir` | Abre la galería en el navegador al terminar. |
| `-v`, `--verbose` | Muestra más detalles. |
| `-h`, `--help` | Muestra la ayuda general o la de un comando, como `waybackpro all --help`. |
| `--version` | Consulta la versión con `waybackpro --version`. |

</details>

<details>
<summary>Búsqueda y selección de capturas</summary>

| Opción | Función |
| --- | --- |
| `-u`, `--user`, `--usuario` | Usuarios, perfiles o enlaces de tweets para `all` o `search`. Se puede repetir. Obligatorio en `search`. |
| `-l`, `--links` | Lee enlaces de un archivo de texto con `all`. Se puede repetir. |
| `--list-only`, `--solo-lista` | Omite la búsqueda de cuentas completas a partir de los enlaces. |
| `--from`, `--desde` | Año o fecha inicial para `all` y `search`, por ejemplo `2019` o `20190601`. |
| `--to`, `--hasta` | Año o fecha final para `all` y `search`. |
| `--no-aliases`, `--sin-alias` | Omite la búsqueda de nombres de usuario anteriores. |
| `--no-profiles`, `--sin-perfiles` | Omite perfiles y cronologías archivados. |
| `--max-pages`, `--max-paginas` | Páginas de perfil por cuenta. Por defecto 600. Usa 0 para omitirlas. |
| `--max-captures`, `--max-capturas` | Capturas que se prueban por tweet. Por defecto 4. |

</details>

<details>
<summary>Archivos multimedia, reintentos y verificación</summary>

| Opción | Función |
| --- | --- |
| `--no-cdn`, `--sin-cdn` | Omite los servidores de archivos de Twitter, que también se consultan por defecto. |
| `--no-syndication`, `--sin-syndication` | Desactiva la consulta alternativa a Twitter Syndication. |
| `--profile-images`, `--perfil` | Incluye fotos de perfil y portadas. |
| `--no-thumbnails`, `--sin-miniaturas` | Omite miniaturas de video. |
| `--force`, `--forzar` | Reintenta elementos marcados como faltantes o vacíos. |
| `--index-only`, `--solo-indice` | Con `retry`, reanuda búsquedas sin procesar descargas. |
| `--hash` | Con `verify`, compara los archivos multimedia con sus hashes SHA-256 guardados. |

</details>

<details>
<summary>Red, proxies y límites</summary>

| Opción | Función |
| --- | --- |
| `--threads`, `--hilos` | Descargas en paralelo con límite compartido. Por defecto 4. |
| `--rps` | Peticiones por segundo a Wayback. Por defecto 1. |
| `--rps-cdx` | Peticiones por segundo a CDX. Por defecto 0.35. |
| `--timeout` | Tiempo de espera en segundos. Por defecto 45, o 150 para el índice. |
| `--retries`, `--reintentos` | Reintentos por petición ante errores de red. Por defecto 4. |
| `--limit`, `--limite` | Limita los elementos procesados. Por defecto 0, sin límite. |
| `--max-requests`, `--max-peticiones` | Limita las peticiones HTTP entre todos los hilos, incluidos reintentos y redirecciones. |
| `--proxy` | Añade la URL de un proxy. Se puede repetir. |
| `--proxies` | Lee un archivo con un proxy por línea. |
| `--insecure`, `--inseguro` | Desactiva la verificación de certificados TLS. |

</details>

<details>
<summary>Configuración, alias y proyectos anteriores</summary>

- `WAYBACK_DIR` define la carpeta de proyectos. El comando instalado usa `archives/` en el directorio actual. La versión portable usa `archives/` junto a `wayback.py`.
- `WAYBACK_LANG` fija el idioma predeterminado (`en` o `es`). Si se omite, se usa el idioma del sistema.
- `WAYBACK_PROXY` acepta una lista de proxies separados por comas.

Puedes usar el nombre de usuario como atajo de `all -u`. Los comandos en español funcionan en ambos idiomas. Para abrir un proyecto anterior, indica la carpeta que lo contiene con `--folder`. Al abrirlo, se cambia el nombre de `proyecto.db` a `project.db` si este último no existe.

```sh
waybackpro @ACCOUNT
waybackpro todo -u ACCOUNT --abrir
waybackpro status -p NAME --folder ./backup
```

</details>

[Licencia MIT](LICENSE) · [Licencia de la fuente](waybackpro/assets/OFL.txt) · [Seguridad](SECURITY.md) · [Historial de cambios](CHANGELOG.md)

*La cuenta y los tweets del ejemplo son ficticios. Imágenes cortesía de NASA, ESA/Samantha Cristoforetti, NASA/JPL y el Space Science Institute.*
