# -*- coding: utf-8 -*-
"""
Actualizador de Mi Caja.

1. buscar_y_descargar(): compara el archivo VERSION local con el de GitHub. Si el
   de GitHub es mayor, baja el programa a .actualizacion/nueva (sin instalarlo).
2. aplicar(): al reiniciar, reemplaza los archivos del programa. Los anteriores
   quedan en .actualizacion/anterior por si hay que volver atras.

Nunca toca datos.db ni la carpeta backups.
"""

import io
import os
import re
import shutil
import ssl
import urllib.error
import urllib.request
import zipfile

REPO = "Miloro/mi-kiosco"
RAMA = "main"
URL_VERSION = f"https://raw.githubusercontent.com/{REPO}/{RAMA}/VERSION"
URL_ZIP = f"https://codeload.github.com/{REPO}/zip/refs/heads/{RAMA}"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRABAJO = os.path.join(BASE_DIR, ".actualizacion")
NUEVA = os.path.join(TRABAJO, "nueva")
ANTERIOR = os.path.join(TRABAJO, "anterior")

OBLIGATORIOS = {"app.py", "actualizador.py", "VERSION", "requirements.txt",
                "templates/base.html", "static/style.css"}


class ErrorActualizacion(Exception):
    """Problema con un mensaje pensado para mostrarle al usuario."""


def _leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def version_actual():
    return _leer(os.path.join(BASE_DIR, "VERSION")) or "0"


def version_pendiente():
    """Version ya descargada que espera el reinicio ('' si no hay)."""
    return _leer(os.path.join(NUEVA, "VERSION"))


def _clave(version):
    """'1.10.0' -> (1, 10), para comparar numeros y no texto."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", version):
        raise ErrorActualizacion("El número de versión de GitHub no es válido.")
    partes = [int(p) for p in version.split(".")]
    while partes and partes[-1] == 0:
        partes.pop()
    return tuple(partes)


def _bajar(url):
    ctx = ssl.create_default_context()
    try:
        import certifi  # en Windows pueden faltar certificados del sistema
        ctx.load_verify_locations(certifi.where())
    except ImportError:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "MiCaja", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ErrorActualizacion("No se encontró el programa en GitHub (¿el repositorio está privado?).")
        raise ErrorActualizacion(f"GitHub respondió con un error ({e.code}). Probá más tarde.")
    except OSError:  # incluye URLError y tiempo agotado
        raise ErrorActualizacion("No se pudo conectar con GitHub. Revisá la conexión a internet.")


def _es_del_programa(nombre):
    partes = nombre.split("/")
    if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in partes):
        return False
    if len(partes) == 1:
        return nombre.endswith(".py") or nombre in ("VERSION", "requirements.txt")
    return partes[0] in ("templates", "static")


def _archivos_del_zip(contenido):
    """{'app.py': bytes, ...} solo con los archivos del programa."""
    try:
        archivos = {}
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            for info in z.infolist():
                # GitHub mete todo dentro de una carpeta "mi-kiosco-main/"
                nombre = info.filename.partition("/")[2]
                if not info.is_dir() and _es_del_programa(nombre):
                    archivos[nombre] = z.read(info)
    except zipfile.BadZipFile:
        raise ErrorActualizacion("La descarga llegó dañada. Probá de nuevo.")
    if not OBLIGATORIOS <= archivos.keys():
        raise ErrorActualizacion("La versión de GitHub está incompleta. No se cambió nada.")
    for nombre, datos in archivos.items():
        if nombre.endswith(".py"):
            try:
                compile(datos, nombre, "exec")
            except (SyntaxError, ValueError):
                raise ErrorActualizacion(f"La versión de GitHub tiene un error en {nombre}. No se cambió nada.")
    return archivos


def buscar_y_descargar():
    """Devuelve la version nueva si la descargo, o None si ya esta al dia."""
    actual = _clave(version_actual())
    publicada = _bajar(URL_VERSION).decode("utf-8", "replace").strip()
    if _clave(publicada) <= actual:
        return None
    if os.path.isdir(os.path.join(BASE_DIR, ".git")):
        raise ErrorActualizacion(
            f"En GitHub está la versión {publicada}, pero esta es la carpeta de desarrollo: "
            "acá se actualiza con git pull, para no pisar tus cambios.")

    archivos = _archivos_del_zip(_bajar(URL_ZIP))
    publicada = archivos["VERSION"].decode("utf-8", "replace").strip()
    if _clave(publicada) <= actual:
        return None
    locales = _leer(os.path.join(BASE_DIR, "requirements.txt")).split()
    if archivos["requirements.txt"].decode("utf-8", "replace").split() != locales:
        raise ErrorActualizacion(
            f"La versión {publicada} necesita componentes nuevos: hay que instalarla a mano con el pendrive.")

    descargando = os.path.join(TRABAJO, "descargando")
    try:
        shutil.rmtree(descargando, ignore_errors=True)
        for nombre, datos in archivos.items():
            ruta = os.path.join(descargando, *nombre.split("/"))
            os.makedirs(os.path.dirname(ruta), exist_ok=True)
            with open(ruta, "wb") as f:
                f.write(datos)
        if os.path.isdir(NUEVA):
            shutil.rmtree(NUEVA)
        os.rename(descargando, NUEVA)  # recien ahora cuenta como descargada
    except OSError as e:
        raise ErrorActualizacion(f"No se pudo guardar la actualización: {e}")
    return publicada


def _listar(carpeta):
    """Archivos de la carpeta; VERSION ultimo, porque marca que termino."""
    lista = [os.path.relpath(os.path.join(d, n), carpeta)
             for d, _, nombres in os.walk(carpeta) for n in nombres]
    return sorted(lista, key=lambda n: (n == "VERSION", n))


def _copiar_encima(origen):
    for nombre in _listar(origen):
        destino = os.path.join(BASE_DIR, nombre)
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        tmp = destino + ".tmp"
        shutil.copyfile(os.path.join(origen, nombre), tmp)
        os.replace(tmp, destino)


def aplicar():
    """Instala la version descargada. Si algo falla, deja la anterior."""
    shutil.rmtree(ANTERIOR, ignore_errors=True)
    for nombre in _listar(NUEVA):
        actual = os.path.join(BASE_DIR, nombre)
        if os.path.exists(actual):
            guardado = os.path.join(ANTERIOR, nombre)
            os.makedirs(os.path.dirname(guardado), exist_ok=True)
            shutil.copyfile(actual, guardado)
    try:
        _copiar_encima(NUEVA)
    except OSError:
        volver_atras()
        raise
    finally:
        shutil.rmtree(NUEVA, ignore_errors=True)


def volver_atras():
    _copiar_encima(ANTERIOR)
