#!/usr/bin/env python3
"""
Verifica que un access token de Afip SDK sirva, ANTES de cargarlo como secret.

Para qué: GitHub no deja volver a leer un secret una vez guardado. Si se pisa
AFIPSDK_TOKEN con uno que no anda, el bot queda roto y la única salida es ir a
buscar el token viejo al dashboard. Este script contesta "¿este token
autentica?" sin tocar nada y sin gastar automatizaciones.

Uso:
    python3 verificar_token.py
    (pega el token cuando lo pida — no se muestra en pantalla ni queda en el
    historial del terminal)

Lo que NO prueba: que el plan tenga cupo, ni que las claves fiscales de los
clientes sean correctas. Eso lo prueba la corrida real del bot.
"""
import sys
import getpass
import requests

BASE = "https://app.afipsdk.com/api/v1"


def verificar(token: str) -> int:
    headers = {"Authorization": f"Bearer {token}"}
    # Se consulta una automatización que casi con certeza no existe. Lo que
    # importa no es el cuerpo de la respuesta, es el CÓDIGO: 401/403 significa
    # que el token no sirve; cualquier otro significa que Afip SDK lo aceptó y
    # falló después, por el id. Así se valida el auth sin crear nada.
    try:
        r = requests.get(f"{BASE}/automations/0", headers=headers, timeout=30)
    except requests.RequestException as e:
        print(f"✖ No se pudo contactar a Afip SDK: {e}")
        return 2

    if r.status_code in (401, 403):
        print(f"✖ El token NO sirve (HTTP {r.status_code}).")
        print("  Revisá que lo hayas copiado entero y del proyecto correcto.")
        print("  NO lo cargues como secret: el bot quedaría roto.")
        return 1

    print(f"✔ El token autentica correctamente (HTTP {r.status_code}).")
    print("  Ya se puede cargar en GitHub › Settings › Secrets › AFIPSDK_TOKEN.")
    print("  Después correr el workflow a mano y mirar que termine en verde:")
    print("  eso es lo que prueba el circuito completo (cupo + claves + Sheet).")
    return 0


if __name__ == "__main__":
    tok = getpass.getpass("Pegá el access token de Afip SDK (no se va a ver): ").strip()
    if not tok:
        print("✖ No pegaste nada.")
        sys.exit(2)
    sys.exit(verificar(tok))
