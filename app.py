# -*- coding: utf-8 -*-
"""
Sistema de venta con lector de codigo de barras.
- Agregar/editar productos (codigo, nombre, descripcion, precio, stock)
- Productos UNITARIOS (por unidad) o PESABLES (precio por X gramos)
- Pantalla de venta: escanear, sumar en vivo, cerrar venta
- Descuenta el stock al cerrar la venta
- Todo local, sin internet. Los datos quedan en 'datos.db'.
"""

import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import date, datetime

from flask import Flask, g, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

import actualizador

if getattr(sys, "frozen", False):
    # Ejecutable de PyInstaller: plantillas/estilos van empaquetados dentro del
    # .exe; la base de datos queda al lado del .exe para que no se pierda.
    RECURSOS_DIR = sys._MEIPASS
    BASE_DIR = os.path.dirname(sys.executable)
else:
    RECURSOS_DIR = BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# MICAJA_DB: lo usa el lanzador MiCaja.exe para guardar los datos al lado del .exe
DB_PATH = os.environ.get("MICAJA_DB") or os.path.join(BASE_DIR, "datos.db")

app = Flask(
    __name__,
    template_folder=os.path.join(RECURSOS_DIR, "templates"),
    static_folder=os.path.join(RECURSOS_DIR, "static"),
)
# Evitar que el navegador muestre versiones viejas (cache) de las pantallas/estilos
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


# ---------------------------------------------------------------------------
# Registro en consola: todo lo que pasa (y todos los errores) sale en la
# ventana negra de MiCaja.exe, con la hora.
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("micaja")


class _SinEstaticos(logging.Filter):
    """No llenar la consola con los pedidos de estilos/imagenes."""
    def filter(self, record):
        msg = record.getMessage()
        return not any(x in msg for x in ("/static/", "/api/log", "/api/buscar"))


logging.getLogger("werkzeug").addFilter(_SinEstaticos())


@app.errorhandler(Exception)
def _error_no_manejado(e):
    if isinstance(e, HTTPException):  # 404 de una pagina que no existe, etc.
        log.warning("%s %s -> %s %s", request.method, request.path, e.code, e.name)
        return e
    log.exception("ERROR en %s %s", request.method, request.path)
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": f"Error interno: {e}"}), 500
    return f"<h1>Error interno</h1><pre>{e}</pre><p>Mira la consola de Mi Caja.</p>", 500


@app.after_request
def _anotar_rechazos(resp):
    """Si la API rechaza algo (venta vacia, codigo repetido...), decir por que."""
    if resp.status_code >= 400 and resp.is_json and request.path.startswith("/api/"):
        motivo = (resp.get_json(silent=True) or {}).get("error")
        if motivo and not motivo.startswith("Error interno"):
            log.warning("%s %s rechazado: %s", request.method, request.path, motivo)
    return resp


@app.route("/api/log", methods=["POST"])
def api_log():
    """Recibe errores y lecturas del escaner desde el navegador."""
    d = request.get_json(force=True, silent=True) or {}
    nivel = {"error": logging.ERROR, "warn": logging.WARNING}.get(d.get("nivel"), logging.INFO)
    log.log(nivel, "[navegador %s] %s", d.get("pagina", "?"), d.get("mensaje", ""))
    return "", 204


# ---------------------------------------------------------------------------
# Base de datos
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _columnas(con, tabla):
    return {row["name"] for row in con.execute(f"PRAGMA table_info({tabla})")}


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS productos (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo        TEXT    UNIQUE NOT NULL,
            nombre        TEXT    NOT NULL,
            descripcion   TEXT    NOT NULL DEFAULT '',
            tipo          TEXT    NOT NULL DEFAULT 'unitario',  -- 'unitario' | 'pesable'
            precio        REAL    NOT NULL DEFAULT 0,
            unidad_gramos REAL    NOT NULL DEFAULT 0,           -- para pesables: base en gramos
            stock         REAL    NOT NULL DEFAULT 0,           -- unidades o gramos segun tipo
            categoria     TEXT    NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS ventas (
            id     INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha  TEXT    NOT NULL,
            total  REAL    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS venta_items (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            venta_id      INTEGER NOT NULL,
            producto_id   INTEGER,
            codigo        TEXT,
            nombre        TEXT,
            tipo          TEXT    DEFAULT 'unitario',
            precio        REAL,
            unidad_gramos REAL    DEFAULT 0,
            cantidad      REAL,
            subtotal      REAL,
            FOREIGN KEY (venta_id) REFERENCES ventas(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS lotes (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            producto_id   INTEGER NOT NULL,
            codigo_lote   TEXT    NOT NULL DEFAULT '',
            vencimiento   TEXT    NOT NULL DEFAULT '',   -- 'YYYY-MM-DD' o vacio
            cantidad      REAL    NOT NULL DEFAULT 0,
            fecha_ingreso TEXT,
            FOREIGN KEY (producto_id) REFERENCES productos(id) ON DELETE CASCADE
        );

        -- Sin este indice el Historial tarda muchisimo cuando hay miles de ventas
        CREATE INDEX IF NOT EXISTS idx_venta_items_venta ON venta_items(venta_id);
        """
    )

    # --- Migracion: agregar columnas nuevas a bases ya existentes ---
    cols = _columnas(con, "productos")
    if "descripcion" not in cols:
        con.execute("ALTER TABLE productos ADD COLUMN descripcion TEXT NOT NULL DEFAULT ''")
    if "tipo" not in cols:
        con.execute("ALTER TABLE productos ADD COLUMN tipo TEXT NOT NULL DEFAULT 'unitario'")
    if "unidad_gramos" not in cols:
        con.execute("ALTER TABLE productos ADD COLUMN unidad_gramos REAL NOT NULL DEFAULT 0")
    if "categoria" not in cols:
        con.execute("ALTER TABLE productos ADD COLUMN categoria TEXT NOT NULL DEFAULT ''")

    if "medio_pago" not in _columnas(con, "ventas"):
        # Las ventas viejas quedan con '' (sin dato)
        con.execute("ALTER TABLE ventas ADD COLUMN medio_pago TEXT NOT NULL DEFAULT ''")
    cols_items = _columnas(con, "venta_items")
    if "tipo" not in cols_items:
        con.execute("ALTER TABLE venta_items ADD COLUMN tipo TEXT DEFAULT 'unitario'")
    if "unidad_gramos" not in cols_items:
        con.execute("ALTER TABLE venta_items ADD COLUMN unidad_gramos REAL DEFAULT 0")

    con.commit()
    con.close()


# Categorias sugeridas (se puede escribir cualquier otra en el formulario)
CATEGORIAS_SUGERIDAS = [
    "Almacén", "Lácteos", "Bebidas", "Bebidas alcohólicas", "Golosinas",
    "Snacks", "Panadería", "Fiambres y quesos", "Congelados", "Verdulería",
    "Limpieza", "Perfumería e higiene", "Mascotas", "Cigarrillos", "Librería", "Bazar",
]


def _categorias(db):
    """Sugeridas + las que ya se usaron, sin repetir."""
    usadas = [r[0] for r in db.execute(
        "SELECT DISTINCT categoria FROM productos WHERE categoria <> '' ORDER BY categoria COLLATE NOCASE")]
    vistas = {c.lower() for c in CATEGORIAS_SUGERIDAS}
    return CATEGORIAS_SUGERIDAS + [c for c in usadas if c.lower() not in vistas]


def _registrar_lote(db, producto_id, codigo_lote, vencimiento, cantidad):
    if codigo_lote or vencimiento:
        db.execute(
            "INSERT INTO lotes (producto_id, codigo_lote, vencimiento, cantidad, fecha_ingreso) "
            "VALUES (?, ?, ?, ?, ?)",
            (producto_id, codigo_lote, vencimiento, cantidad,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )


# ---------------------------------------------------------------------------
# Pantallas
# ---------------------------------------------------------------------------
@app.route("/")
def venta():
    return render_template("venta.html")


@app.route("/productos")
def productos():
    db = get_db()
    busqueda = (request.args.get("q") or "").strip()
    if busqueda:
        like = f"%{busqueda}%"
        filas = db.execute(
            "SELECT * FROM productos WHERE codigo LIKE ? OR nombre LIKE ? OR descripcion LIKE ? "
            "OR categoria LIKE ? ORDER BY nombre COLLATE NOCASE",
            (like, like, like, like),
        ).fetchall()
    else:
        filas = db.execute(
            "SELECT * FROM productos ORDER BY nombre COLLATE NOCASE"
        ).fetchall()

    # Lotes por producto (para la columna de vencimiento y el desplegable)
    lotes_por_producto = {}
    venc_por_producto = {}
    for row in db.execute("SELECT * FROM lotes ORDER BY vencimiento = '' , vencimiento ASC"):
        lote = dict(row)
        lote.update(_estado_venc(lote["vencimiento"]))
        lotes_por_producto.setdefault(lote["producto_id"], []).append(lote)
        # Guardar el vencimiento mas proximo (no vacio) por producto
        if lote["vencimiento"]:
            actual = venc_por_producto.get(lote["producto_id"])
            if actual is None or lote["vencimiento"] < actual["vencimiento"]:
                venc_por_producto[lote["producto_id"]] = lote

    return render_template(
        "productos.html",
        productos=filas,
        busqueda=busqueda,
        lotes_por_producto=lotes_por_producto,
        venc_por_producto=venc_por_producto,
        categorias=_categorias(db),
    )


@app.route("/productos/ingreso", methods=["POST"])
def ingreso_stock():
    """Ingreso de mercaderia: suma stock y (opcional) registra un lote con vencimiento."""
    db = get_db()
    codigo = (request.form.get("codigo") or "").strip()
    cantidad = _a_numero(request.form.get("cantidad"))
    codigo_lote = (request.form.get("codigo_lote") or "").strip()
    vencimiento = _normalizar_fecha(request.form.get("vencimiento"))

    prod = db.execute("SELECT * FROM productos WHERE codigo = ?", (codigo,)).fetchone()
    if prod is None or cantidad <= 0:
        return redirect(url_for("productos"))

    db.execute("UPDATE productos SET stock = stock + ? WHERE id = ?", (cantidad, prod["id"]))
    _registrar_lote(db, prod["id"], codigo_lote, vencimiento, cantidad)
    db.commit()
    return redirect(url_for("productos"))


@app.route("/lotes")
def lotes():
    db = get_db()
    filas = db.execute(
        "SELECT l.*, p.nombre AS producto_nombre, p.codigo AS producto_codigo, "
        "p.tipo AS producto_tipo "
        "FROM lotes l JOIN productos p ON p.id = l.producto_id "
        "ORDER BY l.vencimiento = '' , l.vencimiento ASC"
    ).fetchall()
    items = []
    for row in filas:
        d = dict(row)
        d.update(_estado_venc(d["vencimiento"]))
        items.append(d)
    return render_template("lotes.html", lotes=items)


@app.route("/lotes/<int:lid>/editar", methods=["POST"])
def editar_lote(lid):
    """Corrige un lote. Si cambia la cantidad (y se pidio), ajusta el stock por la diferencia."""
    db = get_db()
    lote = db.execute("SELECT * FROM lotes WHERE id = ?", (lid,)).fetchone()
    if lote is not None:
        codigo_lote = (request.form.get("codigo_lote") or "").strip()
        vencimiento = _normalizar_fecha(request.form.get("vencimiento"))
        cantidad = max(_a_numero(request.form.get("cantidad")), 0.0)
        db.execute(
            "UPDATE lotes SET codigo_lote = ?, vencimiento = ?, cantidad = ? WHERE id = ?",
            (codigo_lote, vencimiento, cantidad, lid),
        )
        diferencia = round(cantidad - lote["cantidad"], 3)
        if request.form.get("ajustar_stock") and diferencia:
            db.execute("UPDATE productos SET stock = stock + ? WHERE id = ?",
                       (diferencia, lote["producto_id"]))
        db.commit()
    return redirect(url_for("productos") if request.form.get("volver") == "productos"
                    else url_for("lotes"))


@app.route("/lotes/<int:lid>/borrar", methods=["POST"])
def borrar_lote(lid):
    db = get_db()
    db.execute("DELETE FROM lotes WHERE id = ?", (lid,))
    db.commit()
    return redirect(url_for("productos") if request.form.get("volver") == "productos"
                    else url_for("lotes"))


@app.route("/codigos")
def codigos():
    return render_template("codigos.html")


@app.route("/eoq")
def eoq():
    db = get_db()
    productos_lista = db.execute(
        "SELECT codigo, nombre, precio FROM productos ORDER BY nombre COLLATE NOCASE"
    ).fetchall()
    return render_template("eoq.html", productos=productos_lista)


@app.route("/productos", methods=["POST"])
def crear_producto():
    db = get_db()
    datos = _leer_form(request.form)
    if not datos["codigo"] or not datos["nombre"]:
        return redirect(url_for("productos"))
    try:
        cur = db.execute(
            "INSERT INTO productos (codigo, nombre, descripcion, tipo, precio, unidad_gramos, stock, categoria) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (datos["codigo"], datos["nombre"], datos["descripcion"], datos["tipo"],
             datos["precio"], datos["unidad_gramos"], datos["stock"], datos["categoria"]),
        )
        producto_id = cur.lastrowid
    except sqlite3.IntegrityError:
        # Ya existe ese codigo: actualizamos datos y SUMAMOS stock
        db.execute(
            "UPDATE productos SET nombre=?, descripcion=?, tipo=?, precio=?, unidad_gramos=?, "
            "categoria=?, stock = stock + ? WHERE codigo=?",
            (datos["nombre"], datos["descripcion"], datos["tipo"], datos["precio"],
             datos["unidad_gramos"], datos["categoria"], datos["stock"], datos["codigo"]),
        )
        producto_id = db.execute("SELECT id FROM productos WHERE codigo = ?",
                                 (datos["codigo"],)).fetchone()["id"]
    # Primer lote (opcional): mismo stock que se cargo
    _registrar_lote(db, producto_id, (request.form.get("codigo_lote") or "").strip(),
                    _normalizar_fecha(request.form.get("vencimiento")), datos["stock"])
    db.commit()
    return redirect(url_for("productos"))


@app.route("/productos/<int:pid>/editar", methods=["POST"])
def editar_producto(pid):
    db = get_db()
    datos = _leer_form(request.form)
    if datos["codigo"] and datos["nombre"]:
        db.execute(
            "UPDATE productos SET codigo=?, nombre=?, descripcion=?, tipo=?, precio=?, "
            "unidad_gramos=?, stock=?, categoria=? WHERE id=?",
            (datos["codigo"], datos["nombre"], datos["descripcion"], datos["tipo"],
             datos["precio"], datos["unidad_gramos"], datos["stock"], datos["categoria"], pid),
        )
        db.commit()
    return redirect(url_for("productos"))


@app.route("/productos/<int:pid>/borrar", methods=["POST"])
def borrar_producto(pid):
    db = get_db()
    db.execute("DELETE FROM productos WHERE id = ?", (pid,))
    db.commit()
    return redirect(url_for("productos"))


@app.template_filter("fecha_ar")
def fecha_ar(valor):
    """'2026-12-06 14:25:00' -> '06/12/2026 14:25'  y  '2026-12-06' -> '06/12/2026'."""
    valor = str(valor or "").strip()
    for fmt_in, fmt_out in (("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"), ("%Y-%m-%d", "%d/%m/%Y")):
        try:
            return datetime.strptime(valor, fmt_in).strftime(fmt_out)
        except ValueError:
            continue
    return valor


@app.template_filter("plata")
def plata(n):
    """1234567.5 -> '$1.234.567,50' (formato argentino)."""
    txt = f"{float(n or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return "$" + (txt[:-3] if txt.endswith(",00") else txt)


MEDIOS_PAGO = {"efectivo": "Efectivo", "tarjeta": "Tarjeta", "qr": "QR", "transferencia": "Transferencia"}


@app.template_filter("medio_pago")
def medio_pago_txt(valor):
    return MEDIOS_PAGO.get(valor or "", "Sin dato")


@app.route("/ventas")
def historial():
    db = get_db()
    desde = _normalizar_fecha(request.args.get("desde"))
    hasta = _normalizar_fecha(request.args.get("hasta"))
    if desde and hasta and desde > hasta:
        desde, hasta = hasta, desde  # las pusieron al reves
    condiciones, params = [], []
    if desde:
        condiciones.append("substr(fecha, 1, 10) >= ?")
        params.append(desde)
    if hasta:
        condiciones.append("substr(fecha, 1, 10) <= ?")
        params.append(hasta)
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    filtrado = bool(condiciones)

    # Sin filtro: las ultimas 200. Con filtro: todas las del periodo.
    ventas = db.execute(
        "SELECT * FROM ventas" + where + " ORDER BY id DESC" + ("" if filtrado else " LIMIT 200"),
        params,
    ).fetchall()
    items_por_venta = {}
    for v in ventas:
        items_por_venta[v["id"]] = db.execute(
            "SELECT * FROM venta_items WHERE venta_id = ?", (v["id"],)
        ).fetchall()

    resumen = None
    if request.args.get("resumen"):
        tot = db.execute(
            "SELECT COUNT(*) AS cantidad, COALESCE(SUM(total), 0) AS total, "
            "COALESCE(MAX(total), 0) AS maxima FROM ventas" + where, params
        ).fetchone()
        resumen = {
            "cantidad": tot["cantidad"],
            "total": tot["total"],
            "maxima": tot["maxima"],
            "promedio": tot["total"] / tot["cantidad"] if tot["cantidad"] else 0,
            "por_medio": db.execute(
                "SELECT medio_pago, COUNT(*) AS cantidad, SUM(total) AS total FROM ventas"
                + where + " GROUP BY medio_pago ORDER BY total DESC", params
            ).fetchall(),
            "por_dia": db.execute(
                "SELECT substr(fecha, 1, 10) AS dia, COUNT(*) AS cantidad, SUM(total) AS total "
                "FROM ventas" + where + " GROUP BY dia ORDER BY dia", params
            ).fetchall(),
            "productos": db.execute(
                "SELECT vi.nombre, vi.codigo, vi.tipo, SUM(vi.cantidad) AS cantidad, "
                "SUM(vi.subtotal) AS total FROM venta_items vi JOIN ventas v ON v.id = vi.venta_id"
                + where.replace("fecha", "v.fecha") +
                " GROUP BY vi.codigo, vi.nombre, vi.tipo ORDER BY total DESC", params
            ).fetchall(),
        }
        log.info("RESUMEN de ventas %s a %s: %d ventas, total %s",
                 desde or "el principio", hasta or "hoy", resumen["cantidad"], plata(resumen["total"]))

    hoy = date.today()
    return render_template(
        "ventas.html", ventas=ventas, items_por_venta=items_por_venta,
        desde=desde, hasta=hasta, filtrado=filtrado, resumen=resumen,
        hoy=hoy.isoformat(), inicio_mes=hoy.replace(day=1).isoformat(),
    )


# ---------------------------------------------------------------------------
# API (usada por la pantalla de venta)
# ---------------------------------------------------------------------------
def _json_producto(fila):
    return {
        "encontrado": True,
        "id": fila["id"],
        "codigo": fila["codigo"],
        "nombre": fila["nombre"],
        "descripcion": fila["descripcion"],
        "tipo": fila["tipo"],
        "precio": fila["precio"],
        "unidad_gramos": fila["unidad_gramos"],
        "stock": fila["stock"],
        "categoria": fila["categoria"],
    }


@app.route("/api/producto/<codigo>")
def api_producto(codigo):
    db = get_db()
    fila = db.execute(
        "SELECT * FROM productos WHERE codigo = ?", (codigo.strip(),)
    ).fetchone()
    # repr() muestra caracteres invisibles que a veces mete el escaner
    if fila is None:
        log.warning("BUSCAR codigo %r (%d caracteres): NO EXISTE en productos",
                    codigo, len(codigo))
        return jsonify({"encontrado": False}), 404
    log.info("BUSCAR codigo %r: encontrado -> %s", codigo, fila["nombre"])
    return jsonify(_json_producto(fila))


@app.route("/api/buscar")
def api_buscar():
    """Sugerencias mientras se escribe a mano en Venta: busca por codigo,
    nombre, descripcion o categoria. Cada palabra tiene que aparecer."""
    q = (request.args.get("q") or "").strip()
    palabras = q.split()
    if not palabras:
        return jsonify([])
    condiciones, params = [], []
    for p in palabras[:6]:
        condiciones.append("(codigo LIKE ? OR nombre LIKE ? OR descripcion LIKE ? OR categoria LIKE ?)")
        params += [f"%{p}%"] * 4
    filas = get_db().execute(
        "SELECT * FROM productos WHERE " + " AND ".join(condiciones) +
        " ORDER BY (codigo = ?) DESC, (codigo LIKE ?) DESC, (nombre LIKE ?) DESC, nombre COLLATE NOCASE LIMIT 8",
        params + [q, q + "%", q + "%"],
    ).fetchall()
    return jsonify([_json_producto(f) for f in filas])


@app.route("/api/producto-rapido", methods=["POST"])
def api_producto_rapido():
    """Alta rapida de un producto desde la pantalla de venta."""
    db = get_db()
    datos = _leer_form(request.get_json(force=True, silent=True) or {})
    if not datos["codigo"] or not datos["nombre"]:
        return jsonify({"ok": False, "error": "Faltan datos"}), 400
    try:
        cur = db.execute(
            "INSERT INTO productos (codigo, nombre, descripcion, tipo, precio, unidad_gramos, stock, categoria) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (datos["codigo"], datos["nombre"], datos["descripcion"], datos["tipo"],
             datos["precio"], datos["unidad_gramos"], datos["stock"], datos["categoria"]),
        )
        db.commit()
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "El codigo ya existe"}), 409
    fila = db.execute("SELECT * FROM productos WHERE id = ?", (cur.lastrowid,)).fetchone()
    res = _json_producto(fila)
    res["ok"] = True
    return jsonify(res)


@app.route("/api/venta", methods=["POST"])
def api_cerrar_venta():
    """Cierra la venta: registra y descuenta el stock."""
    db = get_db()
    datos = request.get_json(force=True, silent=True) or {}
    items = datos.get("items") or []
    if not items:
        return jsonify({"ok": False, "error": "La venta esta vacia"}), 400
    medio_pago = (datos.get("medio_pago") or "").strip()
    if medio_pago not in MEDIOS_PAGO:
        return jsonify({"ok": False, "error": "Elegi como se paga"}), 400

    total = 0.0
    detalle = []
    for item in items:
        codigo = (item.get("codigo") or "").strip()
        cantidad = _a_numero(item.get("cantidad"))
        if cantidad <= 0:
            continue
        prod = db.execute(
            "SELECT * FROM productos WHERE codigo = ?", (codigo,)
        ).fetchone()
        if prod is None:
            # Producto borrado: usamos los datos que vinieron del carrito
            tipo = item.get("tipo") or "unitario"
            precio = _a_numero(item.get("precio"))
            unidad_gramos = _a_numero(item.get("unidad_gramos"))
            nombre = item.get("nombre") or codigo
            subtotal = _subtotal(tipo, precio, unidad_gramos, cantidad)
            detalle.append(dict(producto_id=None, codigo=codigo, nombre=nombre, tipo=tipo,
                                precio=precio, unidad_gramos=unidad_gramos,
                                cantidad=cantidad, subtotal=subtotal))
            total += subtotal
            continue

        subtotal = _subtotal(prod["tipo"], prod["precio"], prod["unidad_gramos"], cantidad)
        total += subtotal
        detalle.append(dict(producto_id=prod["id"], codigo=prod["codigo"], nombre=prod["nombre"],
                            tipo=prod["tipo"], precio=prod["precio"],
                            unidad_gramos=prod["unidad_gramos"], cantidad=cantidad,
                            subtotal=subtotal))
        # Descontar stock (en unidades o en gramos, segun el tipo)
        db.execute("UPDATE productos SET stock = stock - ? WHERE id = ?",
                   (cantidad, prod["id"]))

    if not detalle:
        return jsonify({"ok": False, "error": "La venta esta vacia"}), 400

    total = round(total, 2)
    cur = db.execute(
        "INSERT INTO ventas (fecha, total, medio_pago) VALUES (?, ?, ?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), total, medio_pago),
    )
    log.info("VENTA #%d cerrada: %s en %s", cur.lastrowid, plata(total), MEDIOS_PAGO[medio_pago])
    venta_id = cur.lastrowid
    for d in detalle:
        db.execute(
            "INSERT INTO venta_items "
            "(venta_id, producto_id, codigo, nombre, tipo, precio, unidad_gramos, cantidad, subtotal) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (venta_id, d["producto_id"], d["codigo"], d["nombre"], d["tipo"],
             d["precio"], d["unidad_gramos"], d["cantidad"], d["subtotal"]),
        )
    db.commit()
    return jsonify({"ok": True, "venta_id": venta_id, "total": total})


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _leer_form(form):
    tipo = "pesable" if (form.get("tipo") or "").strip() == "pesable" else "unitario"
    unidad_gramos = _a_numero(form.get("unidad_gramos"))
    if tipo == "pesable":
        if unidad_gramos <= 0:
            unidad_gramos = 100.0  # base por defecto: 100 g
    else:
        unidad_gramos = 0.0
    return {
        "codigo": (form.get("codigo") or "").strip(),
        "nombre": (form.get("nombre") or "").strip(),
        "descripcion": (form.get("descripcion") or "").strip(),
        "tipo": tipo,
        "precio": _a_numero(form.get("precio")),
        "unidad_gramos": unidad_gramos,
        "stock": _a_numero(form.get("stock")),
        "categoria": (form.get("categoria") or "").strip(),
    }


def _subtotal(tipo, precio, unidad_gramos, cantidad):
    if tipo == "pesable":
        base = unidad_gramos if unidad_gramos and unidad_gramos > 0 else 1.0
        return round(precio * cantidad / base, 2)
    return round(precio * cantidad, 2)


def _a_numero(valor):
    try:
        return round(float(str(valor).replace(",", ".")), 3)
    except (TypeError, ValueError):
        return 0.0


def _normalizar_fecha(valor):
    """Devuelve 'YYYY-MM-DD' si es una fecha valida, si no cadena vacia."""
    valor = (str(valor or "")).strip()
    if not valor:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(valor, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


# Dias desde los cuales se avisa "por vencer"
DIAS_AVISO_VENCIMIENTO = 30


def _estado_venc(venc):
    """Clasifica un vencimiento: vencido / pronto / ok. Devuelve dict para el template."""
    venc = (venc or "").strip()
    if not venc:
        return {"estado": "", "dias": None, "venc_texto": "—"}
    try:
        f = datetime.strptime(venc, "%Y-%m-%d").date()
    except ValueError:
        return {"estado": "", "dias": None, "venc_texto": venc}
    dias = (f - date.today()).days
    if dias < 0:
        estado = "vencido"
    elif dias <= DIAS_AVISO_VENCIMIENTO:
        estado = "pronto"
    else:
        estado = "ok"
    return {"estado": estado, "dias": dias, "venc_texto": f.strftime("%d/%m/%Y")}


# ---------------------------------------------------------------------------
# Backup: guardar / cargar el estado completo (productos, lotes, ventas)
# ---------------------------------------------------------------------------
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "backups")
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # archivos de hasta 500 MB


def _copiar_base(origen, destino):
    """Copia una base SQLite entera usando la API de backup (segura aunque
    el sistema este en uso, y funciona en Windows sin pelear con el archivo)."""
    src = sqlite3.connect(origen)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _guardar_backup(motivo):
    """Guarda el estado actual en la carpeta backups. Devuelve el nombre."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    base = f"micaja-{datetime.now():%Y-%m-%d_%H-%M-%S}-{motivo}"
    nombre, n = base + ".db", 2
    while os.path.exists(os.path.join(BACKUP_DIR, nombre)):  # nunca pisar otro backup
        nombre, n = f"{base}-{n}.db", n + 1
    _copiar_base(DB_PATH, os.path.join(BACKUP_DIR, nombre))
    log.info("BACKUP guardado: %s", os.path.join(BACKUP_DIR, nombre))
    return nombre


def _validar_backup(ruta):
    """Devuelve None si el archivo es un backup valido de Mi Caja, o el problema."""
    try:
        con = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
        try:
            if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return "el archivo esta danado"
            tablas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return "no es un archivo de backup de Mi Caja"
    if not {"productos", "ventas"} <= tablas:
        return "no es un archivo de backup de Mi Caja (le faltan los productos o las ventas)"
    return None


def _restaurar_desde(ruta):
    """Guarda el estado actual (por las dudas) y carga el backup."""
    previo = _guardar_backup("antes-de-cargar")
    _copiar_base(ruta, DB_PATH)
    init_db()  # si el backup es de una version vieja, le agrega lo que falte
    log.info("BACKUP cargado desde %s (el estado anterior quedo en %s)", ruta, previo)
    return previo


def _backups_locales():
    if not os.path.isdir(BACKUP_DIR):
        return []
    lista = []
    for n in os.listdir(BACKUP_DIR):
        ruta = os.path.join(BACKUP_DIR, n)
        if n.endswith(".db") and os.path.isfile(ruta):
            lista.append({
                "nombre": n,
                "fecha": datetime.fromtimestamp(os.path.getmtime(ruta)),
                "kb": os.path.getsize(ruta) / 1024,
                "automatico": "antes-de-" in n,
            })
    return sorted(lista, key=lambda b: b["fecha"], reverse=True)


def _resumen_base(ruta):
    con = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("productos", "ventas")}
    finally:
        con.close()


@app.route("/backup")
def backup():
    return render_template(
        "backup.html", seccion="backup", backups=_backups_locales(),
        carpeta=BACKUP_DIR, actual=_resumen_base(DB_PATH),
        ok=request.args.get("ok"), error=request.args.get("error"),
    )


@app.route("/backup/guardar")
def backup_guardar():
    nombre = _guardar_backup("manual")
    return send_file(os.path.join(BACKUP_DIR, nombre), as_attachment=True, download_name=nombre)


@app.route("/backup/descargar/<nombre>")
def backup_descargar(nombre):
    if nombre not in {b["nombre"] for b in _backups_locales()}:
        return redirect(url_for("backup", error="Ese backup no existe."))
    return send_file(os.path.join(BACKUP_DIR, nombre), as_attachment=True, download_name=nombre)


@app.route("/backup/cargar", methods=["POST"])
def backup_cargar():
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename:
        return redirect(url_for("backup", error="Elegí un archivo de backup."))
    os.makedirs(BACKUP_DIR, exist_ok=True)
    tmp = os.path.join(BACKUP_DIR, "_subiendo.tmp")
    archivo.save(tmp)
    try:
        problema = _validar_backup(tmp)
        if problema:
            log.warning("BACKUP rechazado (%s): %s", archivo.filename, problema)
            return redirect(url_for("backup", error=f"No se cargó: {problema}."))
        previo = _restaurar_desde(tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return redirect(url_for("backup", ok=f"Backup \"{archivo.filename}\" cargado. "
                                         f"Lo que había antes quedó guardado como \"{previo}\"."))


@app.route("/backup/restaurar/<nombre>", methods=["POST"])
def backup_restaurar(nombre):
    if nombre not in {b["nombre"] for b in _backups_locales()}:
        return redirect(url_for("backup", error="Ese backup no existe."))
    ruta = os.path.join(BACKUP_DIR, nombre)
    problema = _validar_backup(ruta)
    if problema:
        return redirect(url_for("backup", error=f"No se cargó: {problema}."))
    previo = _restaurar_desde(ruta)
    return redirect(url_for("backup", ok=f"Se volvió al backup \"{nombre}\". "
                                         f"Lo que había antes quedó guardado como \"{previo}\"."))


@app.route("/apagar", methods=["POST"])
def apagar():
    """Lo usa MiCaja.exe para cerrar una version que haya quedado abierta.
    Exige el encabezado X-MiCaja para que una pagina web no pueda llamarlo."""
    if request.remote_addr not in ("127.0.0.1", "::1") or request.headers.get("X-MiCaja") != "apagar":
        return "", 403
    threading.Timer(0.3, lambda: os._exit(0)).start()
    return "ok"


# ---------------------------------------------------------------------------
# Actualizar: baja la version nueva de GitHub y se instala al reiniciar
# ---------------------------------------------------------------------------
ARRANQUE = f"{os.getpid()}-{time.time()}"  # distinto en cada arranque
_servidor = None
_reiniciar = threading.Event()
_candado_actualizar = threading.Lock()


def _pedido_propio():
    """El encabezado impide que otra pagina web llame a estas direcciones."""
    return request.headers.get("X-MiCaja") == "actualizar"


@app.route("/actualizar")
def actualizar():
    return render_template("actualizar.html", seccion="actualizar", arranque=ARRANQUE,
                           version=actualizador.version_actual(),
                           pendiente=actualizador.version_pendiente())


@app.route("/api/actualizar/estado")
def api_actualizar_estado():
    return jsonify({"arranque": ARRANQUE})


@app.route("/api/actualizar/buscar", methods=["POST"])
def api_actualizar_buscar():
    if not _pedido_propio():
        return "", 403
    try:
        with _candado_actualizar:
            nueva = actualizador.buscar_y_descargar()
    except actualizador.ErrorActualizacion as e:
        return jsonify({"ok": False, "error": str(e)}), 502
    log.info("ACTUALIZAR: %s", f"se descargo la version {nueva}" if nueva else "ya esta al dia")
    return jsonify({"ok": True, "nueva": nueva})


@app.route("/api/actualizar/reiniciar", methods=["POST"])
def api_actualizar_reiniciar():
    if not _pedido_propio():
        return "", 403
    if not actualizador.version_pendiente() or _servidor is None:
        return jsonify({"ok": False, "error": "No hay ninguna actualización descargada."}), 409
    # Frena el servidor; el programa principal instala y vuelve a arrancar
    _reiniciar.set()
    threading.Timer(0.5, _servidor.shutdown).start()
    return jsonify({"ok": True})


def _arrancar_de_nuevo():
    """Arranca el programa en esta misma ventana y espera a que termine."""
    return subprocess.call([sys.executable] + sys.argv,
                           env=dict(os.environ, MICAJA_SIN_NAVEGADOR="1"))


def _instalar_y_arrancar():
    """Instala la actualizacion descargada. Si la version nueva no arranca,
    vuelve a la anterior. Devuelve el codigo de salida del programa."""
    try:
        if os.path.exists(DB_PATH):
            _guardar_backup("antes-de-actualizar")
        actualizador.aplicar()
        log.info("ACTUALIZAR: instalada la version %s", actualizador.version_actual())
    except Exception:
        log.exception("ACTUALIZAR: no se pudo instalar, sigue la version anterior")
        return _arrancar_de_nuevo()
    inicio = time.monotonic()
    codigo = _arrancar_de_nuevo()
    if codigo != 0 and time.monotonic() - inicio < 20:
        log.error("ACTUALIZAR: la version nueva no arranca, se vuelve a la anterior")
        actualizador.volver_atras()
        codigo = _arrancar_de_nuevo()
    return codigo


def _evitar_congelamiento():
    """En Windows, un clic en la ventana negra entra en modo seleccion y congela
    el programa hasta apretar Esc. Se desactiva esa "edicion rapida"."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetStdHandle.restype = wintypes.HANDLE
        k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        entrada = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        modo = wintypes.DWORD()
        # 0x40 = ENABLE_QUICK_EDIT_MODE, 0x80 = ENABLE_EXTENDED_FLAGS
        if not (k32.GetConsoleMode(entrada, ctypes.byref(modo))
                and k32.SetConsoleMode(entrada, (modo.value & ~0x40) | 0x80)):
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception as e:
        log.warning("No se pudo evitar que la ventana se congele al hacerle clic: %s", e)


def _abrir_navegador():
    webbrowser.open("http://localhost:5000")


if __name__ == "__main__":
    _evitar_congelamiento()
    log.info("Base de datos: %s", DB_PATH)
    try:
        # Se descargo una actualizacion y cerraron sin tocar "Reiniciar ahora".
        # (Con MICAJA_SIN_NAVEGADOR ya venimos de instalar: no repetir.)
        if actualizador.version_pendiente() and not os.environ.get("MICAJA_SIN_NAVEGADOR"):
            threading.Timer(5, _abrir_navegador).start()
            sys.exit(_instalar_y_arrancar())

        init_db()
        _servidor = make_server("127.0.0.1", 5000, app, threaded=True)
        log.info("Mi Caja %s funcionando en http://localhost:5000", actualizador.version_actual())
        if not os.environ.get("MICAJA_SIN_NAVEGADOR"):
            threading.Timer(1.2, _abrir_navegador).start()
        _servidor.serve_forever()
        # Se llega aca si se pidio reiniciar para actualizar (o con Ctrl+C)
        _servidor.server_close()
        sys.exit(_instalar_y_arrancar() if _reiniciar.is_set() else 0)
    except KeyboardInterrupt:
        sys.exit(0)
