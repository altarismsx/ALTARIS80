"""Pruebas sin hardware: python3 -B -m unittest discover -s pc -v"""
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import fabrica


class SerieSimulada:
    """Extremo MS-Link simulado. El Enlace de producción arma los bloques USB."""

    def __init__(self, respuestas):
        self.respuestas = iter(respuestas)
        self.pendiente = bytearray()
        self.envios = []
        self.datos = bytearray()
        self.cerrado = False

    def open(self):
        pass

    def close(self):
        self.cerrado = True

    def reset_input_buffer(self):
        self.pendiente.clear()

    def readline(self):
        return self.read(len(self.pendiente))

    def read(self, n):
        r = bytes(self.pendiente[:n])
        del self.pendiente[:n]
        return r

    def write(self, comando):
        if self.pendiente:
            raise AssertionError("Faltó leer la respuesta anterior")
        if comando == b"P":
            self.pendiente.extend(b"MSLINK OK 4\n")
        elif comando[:1] == b"W":
            if not 1 <= comando[1] <= 32 or comando[1] != len(comando) - 2:
                raise AssertionError("Bloque USB inválido")
            self.datos.extend(comando[2:])
            self.pendiente.extend(b"K")
        elif comando == b"R\x01":
            if self.datos:
                self.envios.append(bytes(self.datos))
                self.datos.clear()
            r = next(self.respuestas)
            self.pendiente.extend(b"T" if r is None else bytes([ord("K"), r]))
        else:
            raise AssertionError(f"Comando inesperado: {comando!r}")
        return len(comando)


class PruebasFabrica(unittest.TestCase):
    def setUp(self):
        self.salida = io.StringIO()
        for canal in ("stdout", "stderr"):
            redirigir = patch("sys." + canal, self.salida)
            redirigir.start()
            self.addCleanup(redirigir.stop)
        simular = patch("altaris_pc.serial.Serial")
        self.serie = simular.start()
        self.addCleanup(simular.stop)

    def instalar(self, respuestas):
        self.usb = SerieSimulada(respuestas)
        self.serie.return_value = self.usb
        with patch("builtins.input", return_value="BORRAR SIN RESPALDO"):
            fabrica.ejecutar("instalar", "SIMULADO")

    def test_verificar_no_abre_puerto(self):
        fabrica.ejecutar("verificar", None)
        self.serie.assert_not_called()

    def test_cancelar_antes_de_conectar(self):
        with patch("builtins.input", return_value="SI"):
            with self.assertRaisesRegex(fabrica.Error, "Cancelado"):
                fabrica.ejecutar("instalar", "SIMULADO")
        self.serie.assert_not_called()

    def test_binario_alterado(self):
        with patch("fabrica.imagen_altaris", return_value=bytes(245760)):
            with self.assertRaisesRegex(fabrica.Error, "no coincide"):
                fabrica.ejecutar("instalar", "SIMULADO")
        self.serie.assert_not_called()

    def test_prueba_solo_manda_0a(self):
        usb = SerieSimulada([6])
        self.serie.return_value = usb
        fabrica.ejecutar("probar", "SIMULADO")
        self.assertEqual(usb.envios, [b"\x0a"])
        self.assertFalse(usb.datos)
        self.assertTrue(usb.cerrado)

    def test_k_del_arduino_no_es_ack_de_la_rom(self):
        with self.assertRaisesRegex(fabrica.Error, "Inicio"):
            self.instalar([ord("K")])
        self.assertEqual(self.usb.envios, [b"\x0a"])
        self.assertFalse(self.usb.datos)
        self.assertTrue(self.usb.cerrado)

    def test_sin_confirmacion_de_borrado_no_manda_datos(self):
        with self.assertRaisesRegex(fabrica.Error, "Fin del borrado"):
            self.instalar([6, 6, 6, 0x15])
        self.assertEqual(len(self.usb.envios), 3)
        self.assertFalse(self.usb.datos)
        self.assertIn("NO apagues", self.salida.getvalue())

    def test_timeout_de_sector_no_reenvia_a_ciegas(self):
        with self.assertRaisesRegex(fabrica.Error, "Sector 0"):
            self.instalar([6] * 4 + [None])
        self.assertEqual(len(self.usb.envios), 4)
        self.assertTrue(self.usb.cerrado)

    def test_nak_persistente_no_manda_fin(self):
        with self.assertRaisesRegex(fabrica.Error, "rechazado tres veces"):
            self.instalar([6] * 4 + [0x15] * 3)
        self.assertEqual(len(self.usb.envios), 6)
        self.assertEqual(self.usb.envios[3:], [self.usb.envios[3]] * 3)

    def test_transferencia_completa(self):
        # La ROM tarda en borrar y pide repetir el sector 1 una vez.
        self.instalar([6, 6, 6, None, 6, 6, 0x15] + [6] * 4096)
        self.assertTrue(self.usb.cerrado)
        self.assertFalse(self.usb.datos)
        inicio, borrar, preliminar, *paquetes, fin = self.usb.envios
        self.assertEqual((inicio, borrar), (b"\x0a", b"\x05"))
        relleno = b"\xff" * 256
        self.assertEqual(preliminar, bytes.fromhex("1B FF FF 00 00 00") + relleno + b"\xe7")
        self.assertEqual(fin, bytes.fromhex("1B 00 00 FF FF 00") + relleno + b"\xe7")
        self.assertEqual(paquetes[1], paquetes[2])
        del paquetes[2]
        self.assertEqual(len(paquetes), 4096)
        rom = bytearray()
        for i, p in enumerate(paquetes):
            self.assertEqual(len(p), 263)
            self.assertEqual(p[:6], bytes([0x1B, 255, 255, i % 256, i // 256, 0]))
            self.assertEqual(sum(p) % 256, 0)
            rom.extend(p[6:-1])
        kit = (Path(__file__).resolve().parents[1] / "ALTARIS80.BIN").read_bytes()
        self.assertEqual(rom, kit + b"\xff" * (1048576 - len(kit)))
        self.assertEqual(sum(rom) % 65536, 0x0774)
        self.assertIn("0774", self.salida.getvalue())
