"""Render the actual template so CSS cannot break Jinja parsing unnoticed."""
import unittest
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined


class CommandCenterTemplate(unittest.TestCase):
    def test_standalone_and_embedded(self):
        root = Path(__file__).resolve().parents[1] / "templates"
        env = Environment(loader=FileSystemLoader(root), undefined=StrictUndefined, autoescape=True)
        template = env.get_template("command_center.html")
        for embedded in (False, True):
            with self.subTest(embedded=embedded):
                args = {"embedded": "1"} if embedded else {}
                html = template.render(request=SimpleNamespace(args=args))
                self.assertIn('<body class="embedded">' if embedded else '<body>', html)
                for symbol in ("SPY", "QQQ", "IWM"):
                    self.assertIn(f'id="oi{symbol}"', html)
                self.assertIn('id="radarList"', html)
