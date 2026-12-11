#!/usr/bin/env bash
# Genera dist/MiCaja/ (y dist/MiCaja.zip): una carpeta para Windows que no
# necesita Python instalado. Se abre con doble clic en MiCaja.exe.
#
#   MiCaja/
#     MiCaja.exe      <- lanzador (con icono)
#     LEEME.txt
#     sistema/        <- Python portable + Flask + la app
#     datos.db        <- se crea solo la primera vez
#
# Se compila desde Linux. Requiere: curl, go, bsdtar, python3, rsvg-convert.
set -euo pipefail
cd "$(dirname "$0")"

PYVER=3.12.10
CACHE=.compilar_cache
EMBED="$CACHE/python-$PYVER-embed-amd64.zip"
OUT=dist/MiCaja
SIS="$OUT/sistema"

mkdir -p "$CACHE"
[ -f "$EMBED" ] || curl -fL -o "$EMBED" "https://www.python.org/ftp/python/$PYVER/python-$PYVER-embed-amd64.zip"

# Conservar datos.db si ya habia una carpeta armada
rm -rf "$SIS" "$OUT/MiCaja.exe" dist/MiCaja.exe dist/MiCaja.zip
mkdir -p "$SIS/python"

# --- Python portable ---
bsdtar -xf "$EMBED" -C "$SIS/python"
printf 'python312.zip\r\n.\r\nLib\\site-packages\r\n..\r\nimport site\r\n' > "$SIS/python/python312._pth"

# --- Flask y dependencias, version para Windows ---
[ -x "$CACHE/pip-venv/bin/pip" ] || python3 -m venv "$CACHE/pip-venv"
"$CACHE/pip-venv/bin/pip" install -q --disable-pip-version-check \
  --target "$SIS/python/Lib/site-packages" \
  --platform win_amd64 --python-version 3.12 --implementation cp --only-binary=:all: \
  -r requirements.txt colorama certifi
rm -rf "$SIS/python/Lib/site-packages/bin"

# --- La app ---
cp -r ./*.py VERSION requirements.txt templates static "$SIS/"
find "$OUT" -name __pycache__ -prune -exec rm -rf {} +

# --- Lanzador MiCaja.exe (icono + datos del programa) ---
python3 lanzador/generar_recursos.py
rm -rf lanzador/__pycache__
(cd lanzador && GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -trimpath \
  -ldflags "-X 'main.version=$(date "+%d/%m/%Y %H:%M")'" -o "../$OUT/MiCaja.exe" .)

# --- Instrucciones ---
python3 - "$OUT/LEEME.txt" <<'EOF'
import sys
open(sys.argv[1], "w", newline="\r\n").write("""MI CAJA - Sistema de Venta (no necesita instalar nada)

1. Copia esta carpeta MiCaja COMPLETA a la PC, por ejemplo a C:\\MiCaja
   (no la pongas en "Archivos de programa").
2. Doble clic en MiCaja.exe. Se abre el sistema en el navegador.
3. Para cerrarlo, cerra la ventana negra.

Tip: clic derecho en MiCaja.exe > Enviar a > Escritorio (crear acceso directo).

DATOS: se guardan en datos.db, en esta misma carpeta.
- Copia de seguridad: en el programa, menu Otros > Backup > "Guardar backup ahora".
  Las copias tambien quedan en la carpeta "backups".
- Actualizar el programa: menu Otros > Actualizar (necesita internet).
  A mano: reemplaza todo MENOS datos.db y la carpeta backups.
""")
EOF

(cd dist && bsdtar -a --exclude "MiCaja/datos.db" --exclude "MiCaja/backups" -cf MiCaja.zip MiCaja)
echo "Listo: dist/MiCaja/  (y dist/MiCaja.zip para llevar)"
