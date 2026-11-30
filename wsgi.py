"""WSGI entry point for a single web worker."""

from database import init_db
from web.app import app

init_db()
