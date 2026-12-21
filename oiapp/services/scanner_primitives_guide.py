# oiapp/services/scanner_primitives_guide.py
"""In-app primitive reference, rendered from the live function catalog.

The lightweight /scanner-builder/api/function_catalog endpoint supplies the
same enriched metadata used by Scanner Builder help: signatures, examples,
parameter descriptions, aliases and return-field types. Examples include
curated calls, parsed built-in queries/result columns and no-argument calls
for signatures with defaults. No saved-scanner database access is needed.
"""

from __future__ import annotations

from flask import Blueprint, render_template

scanner_primitives_guide_bp = Blueprint("scanner_primitives_guide", __name__, url_prefix="/scanner-primitives-guide")


@scanner_primitives_guide_bp.route("/")
def page():
    return render_template("scanner_primitives_guide.html")

