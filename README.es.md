# WaybackPro

[English](README.md)

WaybackPro busca en la Wayback Machine los tweets de una cuenta de Twitter/X.
Guarda el texto, las fotos, los vídeos y los GIF que puede recuperar y genera
una galería para consultar sin conexión. En `missing.txt` puedes ver qué faltó.

![Galería sin conexión con buscador y filtro por año](docs/img/gallery-tweets-es.jpg)

La cuenta y los tweets del ejemplo son ficticios. Imágenes cortesía de NASA,
ESA/Samantha Cristoforetti, NASA/JPL y el Space Science Institute.

## Instalación desde PyPI

Necesitas [Python 3.9 o posterior](https://www.python.org/downloads/).

```sh
pip install waybackpro
waybackpro
```

Ejecuta `waybackpro` sin argumentos para abrir el menú interactivo.

## Recuperar una cuenta

Sustituye `CUENTA` por el nombre de usuario sin la arroba.

```sh
waybackpro todo -u CUENTA --abrir
```

WaybackPro guarda el progreso en `archives/CUENTA/`. Pulsa Ctrl+C para detener
la descarga y repite el comando para continuar. Por defecto, también busca
los archivos multimedia en los servidores de Twitter. Añade `--sin-cdn`
para usar solo las copias archivadas.

```sh
waybackpro estado -p CUENTA
waybackpro reintentar -p CUENTA
waybackpro galeria -p CUENTA --abrir
waybackpro todo --help
```

Si copias la galería, mantén juntos `gallery.html` y `media/`. La carpeta
del proyecto también contiene `tweets.csv` y `tweets.json`.

## Ejecutar desde el ZIP o el código fuente

Descomprime el [ZIP de la versión](https://github.com/Hydza/WaybackPro/releases/latest)
o [clona el repositorio](https://github.com/Hydza/WaybackPro).
Desde la carpeta del proyecto, sustituye `waybackpro`
por `python wayback.py` en los ejemplos. También puedes abrir `WAYBACK.bat` en
Windows o ejecutar `sh wayback.sh` en macOS y Linux.

[Licencia MIT](LICENSE) · [Licencia de la fuente](waybackpro/assets/OFL.txt) · [Seguridad](SECURITY.md)
