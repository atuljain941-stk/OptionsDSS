"""Real Flask handlers without importing provider/app startup side effects.

Compile the unchanged route functions, decorators and page/script constants
from production. This preserves Flask's response and template handling while
keeping fixture tests away from live services, credentials and databases.
"""
import ast
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Flask, Response, current_app, jsonify, request, render_template_string

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT/'oiapp/scanners/gex_pine_export.py'


def create_route_app(source_text=None):
    tree = ast.parse(SOURCE.read_text() if source_text is None else source_text)
    names = {'_MARKET_OVERVIEW_TEMPLATE', '_MARKET_OVERVIEW_SCRIPT', '_DELTA_FLOW_SCRIPT'}
    handlers = {'gex_market_overview', 'gex_market_overview_script', 'delta_flow_script', 'gex_overlay_levels'}
    constants = [n for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in handlers]
    assert len(constants) == 3 and len(functions) == 4
    blueprint = Blueprint('gex_route_fixture', __name__)
    namespace = dict(Response=Response, current_app=current_app, jsonify=jsonify,
                     request=request, datetime=datetime, render_template_string=render_template_string,
                     gex_pine_bp=blueprint)
    exec(compile(ast.Module(body=constants+functions, type_ignores=[]), str(SOURCE), 'exec'), namespace)
    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(blueprint, url_prefix='/gex')
    return app
