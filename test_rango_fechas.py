#!/usr/bin/env python3
"""
Tests de la guarda de rango de fechas.   Correr:  python3 test_rango_fechas.py

El 23/12/2026, al estrenar un proyecto nuevo de Afip SDK, la API devolvió
SIEMPRE los mismos 2 comprobantes de ejemplo —del 02/08/2023 y del 09/10/2023,
mismo CAE y mismo importe— para los 10 clientes y para las dos pestañas, aunque
el pedido fuera "09/12/2026 - 22/12/2026". Se escribieron 40 filas falsas en el
Sheet y 16 llegaron a la app.

La señal estaba ahí: pedimos diciembre de 2026 y volvió agosto de 2023. El bot
escribía lo que le daban sin comparar contra lo que había pedido.
"""
import sys
from datetime import date
from sync_comprobantes import filtrar_por_rango

fallos = []


def check(nombre, cond):
    print(("  ok   " if cond else "  FALLA ") + nombre)
    if not cond:
        fallos.append(nombre)


def comp(fecha, extra=None):
    d = {"Fecha de Emisión": fecha, "Imp. Total": "100"}
    if extra:
        d.update(extra)
    return d


desde, hasta = date(2026, 12, 9), date(2026, 12, 22)

print("dentro del rango pasa")
dentro, fuera, sin_fecha = filtrar_por_rango([comp("09/12/2026"), comp("22/12/2026"), comp("15/12/2026")], desde, hasta)
check("los tres entran", len(dentro) == 3 and not fuera and not sin_fecha)

print("\nEL CASO REAL: la API devuelve datos de ejemplo de 2023")
dentro, fuera, sin_fecha = filtrar_por_rango([comp("02/08/2023"), comp("09/10/2023")], desde, hasta)
check("los dos quedan afuera", not dentro and len(fuera) == 2)

print("\nel margen cubre los bordes, no tres años")
dentro, fuera, _ = filtrar_por_rango([comp("08/12/2026"), comp("23/12/2026")], desde, hasta)
check("un día antes y uno después entran (zona horaria / borde de chunk)", len(dentro) == 2)
dentro, fuera, _ = filtrar_por_rango([comp("01/12/2026")], desde, hasta)
check("ocho días antes NO entra", not dentro and len(fuera) == 1)
dentro, fuera, _ = filtrar_por_rango([comp("31/12/2026")], desde, hasta)
check("nueve días después tampoco entra", not dentro and len(fuera) == 1)
# El borde de arriba importa igual que el de abajo: el rango termina en "hoy",
# así que un comprobante con fecha futura es un dato malo, no uno adelantado.
dentro, fuera, _ = filtrar_por_rango([comp("15/03/2027")], desde, hasta)
check("un comprobante del año que viene queda afuera", not dentro and len(fuera) == 1)

print("\nuna fecha ilegible no se tira: perder un comprobante real es peor")
dentro, fuera, sin_fecha = filtrar_por_rango([comp("vaya a saber"), comp("")], desde, hasta)
check("pasan, pero contadas aparte", len(dentro) == 2 and not fuera and len(sin_fecha) == 2)

print("\nacepta los dos formatos de fecha que usa ARCA")
dentro, _, _ = filtrar_por_rango([comp("15/12/2026"), comp("2026-12-15")], desde, hasta)
check("dd/mm/yyyy y yyyy-mm-dd", len(dentro) == 2)

print("\nlista vacía no rompe")
dentro, fuera, sin_fecha = filtrar_por_rango([], desde, hasta)
check("devuelve tres listas vacías", dentro == [] and fuera == [] and sin_fecha == [])

print("\nno reordena ni modifica lo que pasa")
originales = [comp("10/12/2026", {"Cód. Autorización": "A"}), comp("11/12/2026", {"Cód. Autorización": "B"})]
dentro, _, _ = filtrar_por_rango(originales, desde, hasta)
check("mismos objetos y en orden", [d["Cód. Autorización"] for d in dentro] == ["A", "B"])

print()
if fallos:
    print(f"✖ {len(fallos)} fallo(s): {fallos}")
    sys.exit(1)
print("✔ todo bien")


# ─────────────────────────────────────────────────────────────────────────────
# Probar la función pura NO prueba que alguien la llame. Acá se ejercita
# fetch_chunked de verdad, con la API simulada.
# ─────────────────────────────────────────────────────────────────────────────
import sync_comprobantes as sc

print("\nfetch_chunked usa la guarda (no alcanza con que la función exista)")

_original = sc.fetch_with_retry


def _simular(respuesta):
    def fake(token, cuit, username, password, desde_str, hasta_str, tipo):
        return list(respuesta)
    sc.fetch_with_retry = fake


try:
    # EL CASO REAL: la API contesta los 2 de ejemplo de 2023, pidiendo diciembre.
    _simular([comp("02/08/2023"), comp("09/10/2023")])
    try:
        sc.fetch_chunked("tok", "20", "u", "p", date(2026, 12, 9), date(2026, 12, 22), "E")
        check("corta cuando NADA cae en el rango", False)
    except RuntimeError as e:
        check("corta cuando NADA cae en el rango", "rango pedido" in str(e))
        check("el error nombra la causa probable", "demo" in str(e).lower())

    # Mezcla: lo bueno entra, lo de 2023 se descarta y NO corta.
    _simular([comp("15/12/2026", {"Cód. Autorización": "BUENO"}), comp("02/08/2023")])
    r = sc.fetch_chunked("tok", "20", "u", "p", date(2026, 12, 9), date(2026, 12, 22), "E")
    check("deja pasar lo que sí cae en el rango", [c.get("Cód. Autorización") for c in r] == ["BUENO"])

    # Todo bien: no corta ni descarta.
    _simular([comp("15/12/2026"), comp("16/12/2026")])
    r = sc.fetch_chunked("tok", "20", "u", "p", date(2026, 12, 9), date(2026, 12, 22), "E")
    check("un día normal pasa entero", len(r) == 2)

    # Sin resultados no es un error: hay días sin comprobantes.
    _simular([])
    r = sc.fetch_chunked("tok", "20", "u", "p", date(2026, 12, 9), date(2026, 12, 22), "E")
    check("cero comprobantes NO es un error", r == [])
finally:
    sc.fetch_with_retry = _original

print()
if fallos:
    print(f"✖ {len(fallos)} fallo(s): {fallos}")
    sys.exit(1)
print("✔ todo bien (incluido el call site)")
