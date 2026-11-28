"""Ayudas compartidas entre el panel y las migraciones."""


def sincronizar_pagos(con, desde="2025-12"):
    """Cada persona con turno fuera de contrato (en_resultado=0) y pago anotado en Turnos tiene su gasto fijo
    «<persona> (sin boleta)» con ese monto. Si se borra el pago, el gasto se cierra el mes anterior."""
    personas = [r[0] for r in con.execute("SELECT DISTINCT persona FROM turno WHERE en_resultado=0")]
    for p in personas:
        nombre = f"{p} (sin boleta)"
        r = con.execute("SELECT valor FROM parametro WHERE clave=?", ("pago_" + p,)).fetchone()
        fila = con.execute("SELECT id, monto FROM costo_fijo WHERE nombre=? AND hasta IS NULL", (nombre,)).fetchone()
        monto = int(float(r[0])) if r else None
        if monto and not fila:
            con.execute("INSERT INTO costo_fijo(nombre, categoria, monto, desde, hasta, estimado) VALUES (?,?,?,?,NULL,0)",
                        (nombre, "sueldo_sin_boleta", monto, desde))
        elif monto and fila and fila[1] != monto:
            con.execute("UPDATE costo_fijo SET monto=? WHERE id=?", (monto, fila[0]))
        elif not monto and fila:
            from datetime import date
            hoy = date.today()
            ant = f"{hoy.year - (hoy.month == 1)}-{12 if hoy.month == 1 else hoy.month - 1:02d}"
            con.execute("UPDATE costo_fijo SET hasta=? WHERE id=?", (ant, fila[0]))
