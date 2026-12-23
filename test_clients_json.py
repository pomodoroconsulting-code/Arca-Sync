#!/usr/bin/env python3
"""Tests del validador de CLIENTS_JSON.  Correr: python3 test_clients_json.py"""
import sys
from validar_clients import validar

fallos = []


def check(nombre, cond):
    print(("  ok   " if cond else "  FALLA ") + nombre)
    if not cond:
        fallos.append(nombre)


ok_simple = [{"nombre": "Obrador Florida", "username": "23234071344", "password": "x"}]
ok_deleg = [{
    "nombre": "Barragán", "username": "20310889475", "password": "x",
    "entities": [
        {"cuit": "30718439406", "nombre": "Caballito SRL"},
        {"cuit": "30718439407", "nombre": "Palermo SRL"},
    ],
}]

print("lo válido pasa")
err, res = validar(ok_simple)
check("cliente sin entities: el CUIT sale del usuario", not err and res["cuits"] == ["23234071344"])
err, res = validar(ok_deleg)
check("cliente con delegación: cuenta las dos entidades", not err and len(res["cuits"]) == 2)
err, res = validar(ok_simple + ok_deleg)
check("resumen: 2 claves fiscales, 3 CUITs", not err and res["clientes"] == 2 and len(res["cuits"]) == 3)

print("\nlo que rompería el bot se detecta")
err, _ = validar({"nombre": "x"})
check("no es una lista", any("lista" in e.lower() for e in err))
err, _ = validar("[]")
check("un string tampoco es una lista", any("lista" in e.lower() for e in err))
check("lista vacía", validar([])[0])
check("falta password", validar([{"nombre": "A", "username": "20310889475"}])[0])
check("falta nombre", validar([{"username": "20310889475", "password": "x"}])[0])
check("password vacía", validar([{"nombre": "A", "username": "20310889475", "password": "  "}])[0])
check("entity sin cuit", validar([{"nombre": "A", "username": "20310889475", "password": "x",
                                   "entities": [{"nombre": "B"}]}])[0])
check("CUIT que no tiene 11 dígitos", validar([{"nombre": "A", "username": "123", "password": "x"}])[0])

print("\nel duplicado es el error caro: se consultaría dos veces y se paga dos veces")
dup = ok_simple + [{"nombre": "Otro", "username": "23234071344", "password": "y"}]
err, _ = validar(dup)
check("mismo CUIT en dos clientes", any("repetido" in e.lower() for e in err))

print("\nNUNCA devuelve contraseñas: el resumen se puede pegar en un chat")
err, res = validar(ok_simple + ok_deleg)
check("no hay ninguna password en el resumen", "x" not in str(res.get("detalle", "")) or
      all("password" not in str(v).lower() for v in res.values()))
check("el resumen sólo trae nombres y CUITs",
      set(res.keys()) <= {"clientes", "cuits", "detalle"})

print("\nel error nombra QUÉ cliente está mal, no sólo que hay un error")
err, _ = validar([{"nombre": "Kale Sabu", "username": "20310889475"}])
check("dice el nombre del cliente", any("Kale Sabu" in e for e in err))

print()
if fallos:
    print(f"✖ {len(fallos)} fallo(s): {fallos}")
    sys.exit(1)
print("✔ todo bien")
