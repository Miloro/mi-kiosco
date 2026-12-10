#!/usr/bin/env bash
# Mi Caja - Sistema de Venta (equivalente Linux de iniciar.bat)
cd "$(dirname "$0")" || exit 1

echo "============================================"
echo "       MI CAJA - Sistema de Venta"
echo "============================================"
echo

# --- Cerrar cualquier version vieja que haya quedado abierta ---
echo "Cerrando versiones anteriores (si las hay)..."
pkill -f "\.venv/bin/python app\.py" 2>/dev/null
echo

# --- Primera vez: crear entorno e instalar Flask ---
if [ ! -x ".venv/bin/python" ]; then
    echo "Instalando por primera vez. Esto tarda un momento..."
    if ! python3 -m venv .venv; then
        echo
        echo "ERROR: No se pudo crear el entorno. Instala python3 (y python3-venv si tu distro lo separa)."
        exit 1
    fi
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
    echo
    echo "Instalacion lista."
    echo
fi

echo "Abriendo el sistema en tu navegador..."
echo "(Para cerrar el sistema: Ctrl+C o cerra esta terminal)"
echo

exec .venv/bin/python app.py
