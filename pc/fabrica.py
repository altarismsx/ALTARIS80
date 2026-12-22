#!/usr/bin/env python3
"""Actualizador de fábrica de la MailStation DET1. Experimental, sin respaldo.

Protocolo: https://github.com/MichalPleban/mailstation-hardware/blob/main/docs/flash.md
Paquetes inicial y final: https://github.com/MichalPleban/mailstation-mailtransfer
"""
import argparse
import hashlib
import struct
import sys

from altaris_pc import Enlace, Error, barra
from instalador import TAM_PROGRAMA, imagen_altaris, suma16


SHA256_KIT = "0cfd250f9c3cb4ca130a97bfe61e334b0c74063e86b32f5e0b832be3a80d45c3"
TAM_SECTOR = 256
SECTORES = TAM_PROGRAMA // TAM_SECTOR
VACIO = b"\xff" * TAM_SECTOR
ACK = b"\x06"
NAK = b"\x15"
CONFIRMACION = "BORRAR SIN RESPALDO"


def paquete(numero, datos, fin=False):
    # 1B, indicador de fin y sector (little endian), largo 0 = 256 bytes.
    cabecera = struct.pack("<BHHB", 0x1B, 0 if fin else 0xFFFF, numero, 0)
    cuerpo = cabecera + datos
    return cuerpo + bytes([-sum(cuerpo) & 0xFF])


def preparar():
    """Preparar todos los paquetes antes de abrir el puerto o borrar la ROM."""
    datos = imagen_altaris()
    if len(datos) != 245760 or hashlib.sha256(datos).hexdigest() != SHA256_KIT:
        raise Error("ALTARIS80.BIN no coincide con la imagen de este kit. No se grabó nada.")
    # build.py recorta la imagen al final de la última página usada.
    imagen = datos.ljust(TAM_PROGRAMA, b"\xff")
    paquetes = [paquete(i // TAM_SECTOR, imagen[i:i + TAM_SECTOR])
                for i in range(0, TAM_PROGRAMA, TAM_SECTOR)]
    return paquetes, suma16(imagen)


def respuesta(enlace, etapa, espera=0, admite_nak=False):
    # La K del Arduino sólo confirma el transporte. El ACK viene de la ROM.
    try:
        valor = enlace.recibir(1, espera_inicio=espera)
    except Error as e:
        raise Error(f"{etapa}: {e}") from e
    if valor == ACK:
        return True
    if admite_nak and valor == NAK:
        return False
    raise Error(f"{etapa}: se esperaba 06, llegó {valor.hex().upper()}.")


def iniciar(enlace):
    enlace.pedir_version2()
    enlace.mandar(b"\x0a")
    respuesta(enlace, "Inicio del actualizador")


def grabar(enlace, paquetes):
    # No repetir comandos ni paquetes si se pierde una respuesta: no se sabe
    # en qué estado quedó la ROM. Sólo un NAK explícito permite retransmitir.
    enlace.mandar(b"\x05")
    respuesta(enlace, "Orden de borrado")
    enlace.mandar(paquete(0, VACIO))
    respuesta(enlace, "Paquete inicial")
    print("Borrando la memoria de programa...", flush=True)
    respuesta(enlace, "Fin del borrado", espera=120)

    for numero, bloque in enumerate(paquetes):
        for _ in range(3):
            try:
                enlace.mandar(bloque)
            except Error as e:
                raise Error(f"Envío del sector {numero}: {e}") from e
            if respuesta(enlace, f"Sector {numero}", admite_nak=True):
                break
        else:
            raise Error(f"Sector {numero} rechazado tres veces.")
        if (numero + 1) % 32 == 0:
            barra(numero + 1, SECTORES, f"sectores aceptados: {numero + 1}/{SECTORES}")
    print()
    enlace.mandar(paquete(0xFFFF, VACIO, fin=True))
    respuesta(enlace, "Fin de la transferencia", espera=30)


def ejecutar(orden, puerto):
    if orden == "probar":
        enlace = Enlace(puerto)
        try:
            iniciar(enlace)
            print("La MailStation respondió 06. No se envió la orden de borrado.")
            print("Es normal que aparezca un error de cable al vencer la espera.")
        finally:
            enlace.ser.close()
        return

    paquetes, suma = preparar()
    print(f"ALTARIS80.BIN verificado. Imagen: {TAM_PROGRAMA} bytes, "
          f"{len(paquetes)} sectores. Suma ROM esperada: {suma:04X}.")
    if orden == "verificar":
        print("Verificación local. No se abrió el puerto.")
        return
    if orden != "instalar" or len(paquetes) != SECTORES:
        raise Error("Operación o imagen no válida.")

    print(f"\nATENCIÓN: actualización experimental por {puerto}.")
    print("Se pierde el firmware original SIN RESPALDO y el acceso a los datos.")
    print("Un fallo puede dejar la máquina sin arrancar. No hay recuperación garantizada.")
    print("Verificá la fuente, el cable y el menú principal (sin abrir Loader).")
    print("Mantené la computadora despierta. NO apagues ni desconectes nada.")
    if input(f"Para continuar escribí {CONFIRMACION}: ").strip() != CONFIRMACION:
        raise Error("Cancelado antes de abrir el puerto.")

    enlace = Enlace(puerto)
    try:
        iniciar(enlace)
        # No detenerse a pedir confirmación entre el 0A y el 05: la ROM
        # abandona la sesión si se demora el siguiente comando.
        try:
            grabar(enlace, paquetes)
        except (Exception, KeyboardInterrupt):
            print("\nLa grabación puede estar incompleta. NO apagues, reinicies ni "
                  "desconectes la MailStation. Conservá el mensaje de error.", file=sys.stderr)
            raise
    finally:
        enlace.ser.close()
    print(f"Transferencia aceptada. Compará la suma en pantalla con {suma:04X} "
          "y comprobá que arranque ALTARIS. No hubo lectura de verificación.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    comandos = parser.add_subparsers(dest="orden", required=True)
    comandos.add_parser("verificar", help="preparar la imagen sin conectar la MailStation")
    for orden, ayuda in (("probar", "consultar al actualizador sin borrar"),
                         ("instalar", "BORRAR y grabar ALTARIS sin respaldo")):
        cmd = comandos.add_parser(orden, help=ayuda)
        cmd.add_argument("puerto", help="puerto del Arduino, por ejemplo /dev/cu.usbmodem1101")
    args = parser.parse_args()
    try:
        ejecutar(args.orden, getattr(args, "puerto", None))
    except (Error, OSError, EOFError, KeyboardInterrupt) as e:
        print("\n" + (str(e) or "Interrumpido."), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
