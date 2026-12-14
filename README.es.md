# WaybackPro

Recupera tweets, fotos y videos de Wayback Machine en una galería sin conexión.

[English](README.md) | **Español**

[![PyPI](https://img.shields.io/pypi/v/waybackpro?style=flat&color=2563a8)](https://pypi.org/project/waybackpro/)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-2563a8?style=flat)](https://www.python.org/downloads/)
[![Licencia MIT](https://img.shields.io/badge/license-MIT-475569?style=flat)](LICENSE)
[![Pruebas](https://img.shields.io/github/actions/workflow/status/Hydza/WaybackPro/tests.yml?branch=main&label=tests&style=flat)](https://github.com/Hydza/WaybackPro/actions/workflows/tests.yml)

![Galería sin conexión con buscador de tweets, filtro por año y fotos](docs/img/gallery-tweets-es.jpg)

## Inicio rápido

Sustituye `CUENTA` por el nombre de usuario de Twitter/X sin la arroba.

```sh
pip install waybackpro
waybackpro all -u CUENTA --open
```

La galería se abre al terminar la descarga. Para detenerla antes, pulsa Ctrl+C. Repite el comando para continuar.

## Comandos

| Comando | Función |
| --- | --- |
| `waybackpro` | Abre el menú interactivo. |
| `waybackpro search -u CUENTA` | Busca capturas sin descargar las publicaciones. |
| `waybackpro all -l enlaces.txt --list-only` | Procesa los enlaces de la lista sin buscar cuentas completas. |
| `waybackpro projects` | Lista los proyectos guardados. |
| `waybackpro status -p CUENTA` | Muestra el progreso y los archivos pendientes. |
| `waybackpro retry -p CUENTA` | Reanuda las búsquedas incompletas y reintenta las descargas fallidas. |
| `waybackpro verify -p CUENTA --hash` | Comprueba los archivos multimedia con sus hashes SHA-256. |
| `waybackpro gallery -p CUENTA --open` | Regenera las exportaciones y abre la galería. |

En `archives/CUENTA/` encontrarás `gallery.html`, `tweets.csv`, `tweets.json` y un informe de lo que faltó en `missing.txt`. Si copias la galería, mantén juntos `gallery.html` y `media/`.

<details>
<summary>Ejecutar desde el ZIP o el código fuente</summary>

Descomprime el [ZIP de la versión](https://github.com/Hydza/WaybackPro/releases/latest) o [clona el repositorio](https://github.com/Hydza/WaybackPro). Desde la carpeta del proyecto, sustituye `waybackpro` por `python wayback.py` en los comandos.

```sh
python wayback.py all -u CUENTA --open
```

Para abrir el menú interactivo, haz doble clic en `WAYBACK.bat` en Windows o ejecuta `sh wayback.sh` en macOS o Linux.

</details>

<details>
<summary>Fechas, origen de los archivos y límite de peticiones</summary>

```sh
waybackpro all -u CUENTA --from 2019 --to 2021 --no-cdn
waybackpro all --help
```

- `--from` y `--to` aceptan años o fechas en formato `AAAAMMDD`.
- `--no-cdn` usa solo las copias archivadas de los archivos multimedia y omite los servidores de Twitter.
- `--max-requests 500` limita la ejecución a 500 peticiones HTTP, incluidos los reintentos y las redirecciones.

</details>

<details>
<summary>Carpetas de proyectos e idioma</summary>

Usa `-p NOMBRE` para nombrar el proyecto y `--folder RUTA` para elegir dónde guardarlo. Define `WAYBACK_DIR` para cambiar la carpeta predeterminada.

```sh
waybackpro all -u CUENTA -p estudio --folder ./datos --lang es
waybackpro status -p estudio --folder ./datos
```

Usa `--lang es` o `--lang en` para elegir el idioma de la terminal y la galería.

</details>

---

[Licencia de la fuente](waybackpro/assets/OFL.txt) · [Seguridad](SECURITY.md) · [Historial de cambios](CHANGELOG.md)

*La cuenta y los tweets son ficticios. Imágenes cortesía de NASA, ESA/Samantha Cristoforetti, NASA/JPL y el Space Science Institute.*
