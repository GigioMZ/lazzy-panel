import os
import time

# El servidor corre en UTC: sin esto, después de las 21:00 «hoy» ya es mañana (fechas de stock, cortes, recordatorios).
os.environ.setdefault("TZ", "America/Santiago")
if hasattr(time, "tzset"):
    time.tzset()
