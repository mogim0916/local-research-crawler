"""Fail a CLI acceptance probe if it attempts a non-loopback socket connection."""
import ipaddress
import socket

_connect = socket.socket.connect
_getaddrinfo = socket.getaddrinfo


def allowed(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def connect(self, address):
    if isinstance(address, tuple) and not allowed(address[0]):
        raise AssertionError("External network is disabled for archive-stats acceptance")
    return _connect(self, address)


def getaddrinfo(host, *args, **kwargs):
    if host is not None and not allowed(host):
        raise AssertionError("External DNS is disabled for archive-stats acceptance")
    return _getaddrinfo(host, *args, **kwargs)


socket.socket.connect = connect
socket.getaddrinfo = getaddrinfo
