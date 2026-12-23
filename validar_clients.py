#!/usr/bin/env python3
"""
Valida el CLIENTS_JSON antes de guardarlo como secret.

Por qué: el bot hace `json.loads(CLIENTS_JSON)` al arrancar. Un JSON mal
pegado —una coma de más, una llave sin cerrar, un campo con otro nombre— no
rompe al cliente que se agregó: **rompe la corrida entera, para todos**. Y el
error recién aparece a la mañana siguiente.

Este script dice si el JSON sirve, cuántas claves fiscales y cuántos CUITs
tiene, y qué está mal cuando algo falta — nombrando al cliente.

NUNCA imprime contraseñas: el resumen se puede pegar en un chat sin riesgo.

Uso:
    python3 validar_clients.py archivo.json
    pbpaste | python3 validar_clients.py          (desde el portapapeles, en Mac)
"""
import json
import sys

CAMPOS = ("nombre", "username", "password")


def _texto(v) -> str:
    return str(v).strip() if v is not None else ""


def validar(datos):
    """Devuelve (errores, resumen). Sin contraseñas en el resumen, nunca."""
    errores = []
    if not isinstance(datos, list):
        return ["El JSON tiene que ser una LISTA de clientes, entre [ ]."], {}
    if not datos:
        return ["La lista está vacía: el bot no tendría a quién consultar."], {}

    cuits, detalle = [], []
    for i, cli in enumerate(datos, 1):
        if not isinstance(cli, dict):
            errores.append(f"El cliente #{i} no es un objeto {{...}}.")
            continue
        quien = _texto(cli.get("nombre")) or f"#{i}"
        for campo in CAMPOS:
            if not _texto(cli.get(campo)):
                errores.append(f"{quien}: falta «{campo}» o está vacío.")

        entities = cli.get("entities")
        if entities is None:
            entities = [{"cuit": cli.get("cuit", cli.get("username")), "nombre": cli.get("nombre")}]
        if not isinstance(entities, list) or not entities:
            errores.append(f"{quien}: «entities» tiene que ser una lista con al menos un CUIT.")
            continue

        propios = []
        for ent in entities:
            if not isinstance(ent, dict):
                errores.append(f"{quien}: cada entidad tiene que ser {{\"cuit\": ..., \"nombre\": ...}}.")
                continue
            cuit = _texto(ent.get("cuit"))
            nombre_ent = _texto(ent.get("nombre"))
            if not cuit:
                errores.append(f"{quien}: hay una entidad sin «cuit».")
                continue
            if not nombre_ent:
                errores.append(f"{quien}: la entidad {cuit} no tiene «nombre» (va al Sheet como Razón Social).")
            if not (cuit.isdigit() and len(cuit) == 11):
                errores.append(f"{quien}: el CUIT «{cuit}» no son 11 dígitos sin guiones.")
            cuits.append(cuit)
            propios.append(f"{nombre_ent or '?'} ({cuit})")
        detalle.append(f"{quien}: " + ", ".join(propios))

    # Un CUIT repetido no rompe: se consulta dos veces, se paga dos veces y el
    # Sheet recibe las mismas filas por dos caminos.
    for c in sorted({x for x in cuits if cuits.count(x) > 1}):
        errores.append(f"El CUIT {c} está repetido: se consultaría (y se pagaría) dos veces.")

    return errores, {"clientes": len(datos), "cuits": cuits, "detalle": detalle}


def main() -> int:
    crudo = open(sys.argv[1]).read() if len(sys.argv) > 1 else sys.stdin.read()
    try:
        datos = json.loads(crudo)
    except json.JSONDecodeError as e:
        print(f"✖ El texto no es JSON válido: {e}")
        print("  Suele ser una coma de más antes de un ] o }, o comillas raras al copiar.")
        return 1

    errores, resumen = validar(datos)
    for d in resumen.get("detalle", []):
        print("  " + d)
    print(f"\n{resumen.get('clientes', 0)} clave(s) fiscal(es) · {len(resumen.get('cuits', []))} CUIT(s)")
    if errores:
        print(f"\n✖ {len(errores)} problema(s):")
        for e in errores:
            print("  - " + e)
        print("\nNO lo guardes como secret: el bot fallaría para TODOS los clientes.")
        return 1
    print("\n✔ El JSON está bien. Se puede guardar como CLIENTS_JSON.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
