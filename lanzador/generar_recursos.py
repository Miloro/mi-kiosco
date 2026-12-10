"""Genera rsrc_windows_amd64.syso para MiCaja.exe: icono del changuito y
datos del programa (nombre, descripcion, version) que se ven en Propiedades.

Go incluye automaticamente los .syso al compilar para Windows, asi el .exe
queda con icono. Requiere rsvg-convert (paquete librsvg) para pasar el SVG
a PNG. Uso:  python3 generar_recursos.py
"""
import os
import struct
import subprocess
import tempfile
import zlib

AQUI = os.path.dirname(os.path.abspath(__file__))
SVG = os.path.join(AQUI, "changuito.svg")
SALIDA = os.path.join(AQUI, "rsrc_windows_amd64.syso")
TAMANOS = [16, 24, 32, 48, 64, 128, 256]

RT_ICON, RT_GROUP_ICON, RT_VERSION = 3, 14, 16
VERSION = (1, 0, 0, 0)
TEXTOS = {
    "CompanyName": "Mi Caja",
    "FileDescription": "Mi Caja - Sistema de Venta",
    "FileVersion": ".".join(map(str, VERSION)),
    "InternalName": "MiCaja",
    "LegalCopyright": "Copyright (c) 2026 Miloro - Licencia MIT",
    "OriginalFilename": "MiCaja.exe",
    "ProductName": "Mi Caja",
    "ProductVersion": ".".join(map(str, VERSION)),
}
LANG = 0x0409


def pngs():
    datos = []
    with tempfile.TemporaryDirectory() as tmp:
        for t in TAMANOS:
            out = os.path.join(tmp, f"{t}.png")
            subprocess.run(["rsvg-convert", "-w", str(t), "-h", str(t), SVG, "-o", out], check=True)
            with open(out, "rb") as f:
                datos.append((t, f.read()))
    return datos


def png_a_rgba(png):
    """Decodifica un PNG RGBA 8 bits (lo que genera rsvg-convert) a filas de bytes."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat = 8, b""
    while pos < len(png):
        largo, tipo = struct.unpack(">I4s", png[pos:pos + 8])
        cuerpo = png[pos + 8:pos + 8 + largo]
        if tipo == b"IHDR":
            ancho, alto, prof, color, _, _, entrelazado = struct.unpack(">IIBBBBB", cuerpo)
            assert prof == 8 and color == 6 and entrelazado == 0, "se espera PNG RGBA 8 bits"
        elif tipo == b"IDAT":
            idat += cuerpo
        pos += 12 + largo
    crudo = zlib.decompress(idat)
    bpp, paso = 4, ancho * 4
    filas, previa, i = [], bytearray(paso), 0
    for _ in range(alto):
        filtro, fila = crudo[i], bytearray(crudo[i + 1:i + 1 + paso])
        i += 1 + paso
        for x in range(paso):
            a = fila[x - bpp] if x >= bpp else 0
            b = previa[x]
            c = previa[x - bpp] if x >= bpp else 0
            if filtro == 1:
                fila[x] = (fila[x] + a) & 255
            elif filtro == 2:
                fila[x] = (fila[x] + b) & 255
            elif filtro == 3:
                fila[x] = (fila[x] + (a + b) // 2) & 255
            elif filtro == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                fila[x] = (fila[x] + pr) & 255
        filas.append(bytes(fila))
        previa = fila
    return ancho, alto, filas


def png_a_dib(png):
    """Icono en formato BMP clasico (32 bits BGRA + mascara), el que Windows
    espera para los tamanos menores a 256."""
    ancho, alto, filas = png_a_rgba(png)
    cab = struct.pack("<IiiHHIIiiII", 40, ancho, alto * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixeles = bytearray()
    for fila in reversed(filas):  # BMP va de abajo hacia arriba
        for x in range(ancho):
            r, g, b, a = fila[4 * x:4 * x + 4]
            pixeles += bytes((b, g, r, a))
    paso_mascara = ((ancho + 31) // 32) * 4
    mascara = bytearray()
    for fila in reversed(filas):
        bits = bytearray(paso_mascara)
        for x in range(ancho):
            if fila[4 * x + 3] == 0:
                bits[x // 8] |= 0x80 >> (x % 8)
        mascara += bits
    return cab + bytes(pixeles) + bytes(mascara)


def _bloque(clave, valor=b"", hijos=b"", texto=False):
    """Bloque de VS_VERSIONINFO: longitud, largo del valor, tipo, clave, valor, hijos."""
    def pad4(b):
        return b + b"\0" * (-len(b) % 4)
    largo_valor = len(valor) // 2 if texto else len(valor)
    cuerpo = struct.pack("<HHH", 0, largo_valor, 1 if texto else 0)
    cuerpo += (clave + "\0").encode("utf-16-le")
    cuerpo = pad4(cuerpo) + valor
    if hijos:
        cuerpo = pad4(cuerpo) + hijos
    cuerpo = struct.pack("<H", len(cuerpo)) + cuerpo[2:]
    return pad4(cuerpo)


def info_version():
    ms = (VERSION[0] << 16) | VERSION[1]
    ls = (VERSION[2] << 16) | VERSION[3]
    fija = struct.pack(
        "<13I", 0xFEEF04BD, 0x00010000, ms, ls, ms, ls, 0x3F, 0, 0x00040004, 1, 0, 0, 0
    )
    textos = b"".join(
        _bloque(k, (v + "\0").encode("utf-16-le"), texto=True) for k, v in TEXTOS.items()
    )
    tabla = _bloque("040904B0", hijos=textos, texto=True)
    sfi = _bloque("StringFileInfo", hijos=tabla, texto=True)
    var = _bloque("Translation", struct.pack("<HH", 0x0409, 0x04B0))
    vfi = _bloque("VarFileInfo", hijos=var, texto=True)
    return _bloque("VS_VERSION_INFO", fija, sfi + vfi)


def alinear(b, n=8):
    return b + b"\0" * (-len(b) % n)


def main():
    # 256 va en PNG (lo normal); los demas en BMP para maxima compatibilidad
    iconos = [(t, png if t >= 256 else png_a_dib(png)) for t, png in pngs()]

    # Recursos: (tipo, id, bytes)
    recursos = [(RT_ICON, i + 1, png) for i, (_, png) in enumerate(iconos)]
    grupo = struct.pack("<HHH", 0, 1, len(iconos))
    for i, (t, png) in enumerate(iconos):
        lado = 0 if t >= 256 else t
        grupo += struct.pack("<BBBBHHIH", lado, lado, 0, 0, 1, 32, len(png), i + 1)
    recursos.append((RT_GROUP_ICON, 1, grupo))
    recursos.append((RT_VERSION, 1, info_version()))

    tipos = sorted({r[0] for r in recursos})
    por_tipo = {t: sorted([r for r in recursos if r[0] == t], key=lambda r: r[1]) for t in tipos}

    # --- Calcular posiciones del arbol de recursos ---
    def tam_dir(n):
        return 16 + 8 * n

    pos = tam_dir(len(tipos))                      # directorio raiz
    pos_dir_tipo = {}
    for t in tipos:
        pos_dir_tipo[t] = pos
        pos += tam_dir(len(por_tipo[t]))
    pos_dir_lang = {}
    for t in tipos:
        for r in por_tipo[t]:
            pos_dir_lang[(t, r[1])] = pos
            pos += tam_dir(1)
    pos_entrada = {}
    for t in tipos:
        for r in por_tipo[t]:
            pos_entrada[(t, r[1])] = pos
            pos += 16
    pos_datos = {}
    for t in tipos:
        for r in por_tipo[t]:
            pos = (pos + 7) & ~7
            pos_datos[(t, r[1])] = pos
            pos += len(r[2])

    def cab_dir(n):
        return struct.pack("<IIHHHH", 0, 0, 0, 0, 0, n)

    sec = bytearray()
    sec += cab_dir(len(tipos))
    for t in tipos:
        sec += struct.pack("<II", t, 0x80000000 | pos_dir_tipo[t])
    for t in tipos:
        sec += cab_dir(len(por_tipo[t]))
        for r in por_tipo[t]:
            sec += struct.pack("<II", r[1], 0x80000000 | pos_dir_lang[(t, r[1])])
    for t in tipos:
        for r in por_tipo[t]:
            sec += cab_dir(1)
            sec += struct.pack("<II", LANG, pos_entrada[(t, r[1])])
    relocs = []
    for t in tipos:
        for r in por_tipo[t]:
            relocs.append(len(sec))  # campo OffsetToData: es una RVA, se reubica
            sec += struct.pack("<IIII", pos_datos[(t, r[1])], len(r[2]), 0, 0)
    for t in tipos:
        for r in por_tipo[t]:
            sec = bytearray(alinear(bytes(sec)))
            assert len(sec) == pos_datos[(t, r[1])]
            sec += r[2]
    sec = alinear(bytes(sec))

    # --- Objeto COFF (amd64) con una seccion .rsrc ---
    off_datos = 20 + 40
    off_relocs = off_datos + len(sec)
    off_simbolos = off_relocs + 10 * len(relocs)
    cab = struct.pack("<HHIIIHH", 0x8664, 1, 0, off_simbolos, 1, 0, 0)
    seccion = struct.pack(
        "<8sIIIIIIHHI", b".rsrc", 0, 0, len(sec), off_datos, off_relocs, 0,
        len(relocs), 0, 0x40000040,
    )
    rel = b"".join(struct.pack("<IIH", r, 0, 3) for r in relocs)  # IMAGE_REL_AMD64_ADDR32NB
    simbolo = struct.pack("<8sIhHBB", b".rsrc", 0, 1, 0, 3, 0)
    tabla_textos = struct.pack("<I", 4)

    with open(SALIDA, "wb") as f:
        f.write(cab + seccion + sec + rel + simbolo + tabla_textos)
    print("Generado:", SALIDA)


if __name__ == "__main__":
    main()
