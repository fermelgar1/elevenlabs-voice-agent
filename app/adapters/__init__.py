"""Adaptadores a sistemas externos (agenda, CRM, notificaciones).

Cada integración implementa un `Protocol` pequeño; los servicios dependen del
protocolo, no del proveedor, así que cambiar la agenda en memoria por Google
Calendar o el software de la clínica no toca los endpoints.
"""
