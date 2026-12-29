import os
import tempfile
import unittest

from envreads.check import run
from envreads.scan import scan_python, scan_reads
from envreads.settings import resolve_names

V2 = "from pydantic import Field, AliasChoices\nfrom pydantic_settings import BaseSettings, SettingsConfigDict\n"


def reads(source, header=V2):
    return {r.name: r for r in scan_python("config.py", header + source)}


class SettingsReads(unittest.TestCase):
    def test_fields_defaults_and_prefix(self):
        found = reads(
            "from typing import ClassVar, Optional\n"
            "class S(BaseSettings):\n"
            "    model_config = SettingsConfigDict(env_prefix='APP_')\n"
            "    token: str\n"
            "    maybe: Optional[str]\n"
            "    port: int = 80\n"
            "    debug: bool = False\n"
            "    other: str = Field(..., description='x')\n"
            "    name: str = Field('n')\n"
            "    tags: list = Field(default_factory=list)\n"
            "    skip: ClassVar[str] = 'x'\n"
            "    _private: str = 'x'\n"
        )
        self.assertEqual(sorted(found), ["APP_debug", "APP_maybe", "APP_name", "APP_other",
                                         "APP_port", "APP_tags", "APP_token"])
        self.assertEqual({n for n, r in found.items() if r.required},
                         {"APP_token", "APP_maybe", "APP_other"})
        self.assertEqual(found["APP_port"].default, "80")
        self.assertIsNone(found["APP_debug"].default)
        self.assertTrue(found["APP_tags"].has_default)

    def test_aliases_ignore_the_prefix(self):
        found = reads(
            "from typing_extensions import Annotated\n"
            "class S(BaseSettings, env_prefix='APP_'):\n"
            "    a: str = Field('d', validation_alias='WHY')\n"
            "    b: str = Field(alias='ZED')\n"
            "    c: str = Field('d', validation_alias=AliasChoices('ONE', 'TWO'))\n"
            "    d: Annotated[int, Field(validation_alias='DEE')] = 3\n"
            "    e: str = Field('d', validation_alias=make())\n"
        )
        self.assertEqual(set(found), {"WHY", "ZED", "ONE", "DEE", None})
        self.assertEqual(found["ONE"].choices, ("TWO",))
        self.assertEqual(found["DEE"].default, "3")
        self.assertTrue(found["ZED"].required)

    def test_inheritance_and_unknown_prefix(self):
        found = reads(
            "class Base(BaseSettings):\n"
            "    model_config = SettingsConfigDict(env_prefix='B_', case_sensitive=True)\n"
            "    a: str = ''\n"
            "class Kid(Base):\n"
            "    model_config = SettingsConfigDict(env_prefix='K_')\n"
            "    b: str = ''\n"
            "class Unknown(BaseSettings):\n"
            "    model_config = SettingsConfigDict(env_prefix=PREFIX)\n"
            "    c: str = ''\n"
        )
        self.assertEqual(set(found), {"K_a", "K_b", None})
        self.assertFalse(found["K_a"].any_case)

    def test_base_used_directly_is_kept(self):
        found = reads(
            "class Base(BaseSettings):\n    a: str = ''\n"
            "class Kid(Base):\n    model_config = SettingsConfigDict(env_prefix='K_')\n"
            "base = Base()\n"
        )
        self.assertEqual(set(found), {"a", "K_a"})

    def test_pydantic_v1(self):
        found = reads(
            "import pydantic\nfrom typing import Optional\n"
            "class S(pydantic.BaseSettings):\n"
            "    a: Optional[str]\n"
            "    b: str = pydantic.Field('d', env='BEE')\n"
            "    class Config:\n"
            "        env_prefix = 'V_'\n", header="")
        self.assertEqual(set(found), {"V_a", "BEE"})
        self.assertFalse(found["V_a"].required)

    def test_other_classes_named_like_settings_are_ignored(self):
        self.assertEqual(reads("class BaseSettings: pass\nclass S(BaseSettings):\n    a: str\n",
                               header=""), {})
        self.assertEqual(reads("from django_thing import BaseSettings\n"
                               "class S(BaseSettings):\n    a: str\n", header=""), {})

    def test_documented_spelling_and_nested_names(self):
        found = scan_python("config.py", V2 + (
            "class S(BaseSettings, env_nested_delimiter='__'):\n"
            "    log_level: str = 'info'\n"
            "    db: Database = Database()\n"
            "    key: str = Field('', validation_alias=AliasChoices('NEW_KEY', 'OLD_KEY'))\n"
        ))
        names = [r.name for r in resolve_names(found, ["Log_Level", "DB__HOST", "OLD_KEY"])]
        self.assertEqual(names, ["Log_Level", "DB__HOST", "OLD_KEY"])
        self.assertEqual([r.name for r in resolve_names(found, [])], ["LOG_LEVEL", "DB", "NEW_KEY"])


class SettingsProject(unittest.TestCase):
    def test_findings(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "config.py": V2 + (
                    "class Database(BaseSettings, env_prefix='DB_'):\n"
                    "    host: str = 'localhost'\n"
                    "class S(BaseSettings):\n"
                    "    secret_key: str\n"
                    "    port: int = 8000\n"
                    "    region: str = 'eu'\n"
                    "    db: Database = Field(default_factory=Database)\n"
                ),
                ".env.example": "SECRET_KEY=\nPORT=9000\nDB_HOST=localhost\nGONE=1\n",
            }
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            found = sorted((f.kind, f.name) for f in run(root).findings)
        self.assertEqual(found, [("default-mismatch", "PORT"), ("required-empty", "SECRET_KEY"),
                                 ("undocumented", "REGION"), ("unused", "GONE")])

    def test_numeric_defaults_compare_as_numbers_and_strings_stay_strict(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "config.py": V2 + (
                    "class S(BaseSettings):\n"
                    "    timeout: float = 30.0\n"
                    "    ratio: float = Field(0.5)\n"
                    "    retries: int = 3\n"
                    "    version: str = '5.0'\n"
                ),
                ".env.example": "TIMEOUT=30\nRATIO=.50\nRETRIES=4\nVERSION=5\n",
            }
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            found = sorted((f.kind, f.name) for f in run(root).findings)
        self.assertEqual(found, [("default-mismatch", "RETRIES"), ("default-mismatch", "VERSION")])

class AcrossFiles(unittest.TestCase):
    def scan(self, files):
        with tempfile.TemporaryDirectory() as root:
            for name, text in files.items():
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write(text)
            return sorted((r.name, r.path) for r in scan_reads(root)[0])

    def test_bases_and_mixins_through_imports_and_reexports(self):
        found = self.scan({
            "app/__init__.py": "",
            "app/groups/__init__.py": "from .cache import Cache\n",
            "app/groups/cache.py": "from pydantic import BaseModel\n"
                                   "class Cache(BaseModel):\n    cache: str = ''\n",
            "app/base.py": V2 + "class Base(BaseSettings, env_prefix='X_'):\n    a: str = ''\n",
            "app/config.py": "from app.base import Base\nfrom .groups import Cache\n"
                             "class Settings(Cache, Base):\n    b: str = ''\n",
        })
        self.assertEqual(found, [("X_a", "app/base.py"), ("X_b", "app/config.py"),
                                 ("X_cache", "app/groups/cache.py")])

    def test_a_base_reprefixed_elsewhere_and_a_nested_class(self):
        files = {
            "base.py": V2 + "class Base(BaseSettings):\n    a: str = ''\n",
            "db.py": V2 + "class Db(BaseSettings, env_prefix='DB_'):\n    host: str = ''\n",
            "config.py": "from base import Base\nfrom db import Db\n"
                         "class Kid(Base, env_prefix='K_'):\n    db: Db = Db()\n",
        }
        self.assertEqual(self.scan(files), [("DB_host", "db.py"), ("K_a", "base.py")])
        files["use.py"] = "from base import Base\nBase()\n"
        self.assertEqual(self.scan(files), [("DB_host", "db.py"), ("K_a", "base.py"),
                                            ("a", "base.py")])

    def test_a_class_reusing_the_name_of_its_imported_base(self):
        found = self.scan({
            "app/__init__.py": "",
            "app/base.py": V2 + "class Settings(BaseSettings):\n    a: str = ''\n",
            "app/config.py": "from .base import Settings\n"
                             "class Settings(Settings):\n    b: str = ''\n",
        })
        self.assertEqual(found, [("a", "app/base.py"), ("b", "app/config.py")])

    def test_two_classes_with_one_name_in_a_file(self):
        found = self.scan({"config.py": V2 + (
            "class S(BaseSettings, env_prefix='A_'):\n    a: str = ''\n"
            "class First(S):\n    b: str = ''\n"
            "class S(BaseSettings, env_prefix='B_'):\n    c: str = ''\n"
            "class Second(S):\n    d: str = ''\n"
        )})
        self.assertEqual([name for name, _ in found],
                         ["A_a", "A_b", "B_c", "B_d"])

    def test_ambiguous_modules_and_cycles_are_left_alone(self):
        base = V2 + "class Base(BaseSettings):\n    a: str = ''\n"
        self.assertEqual(self.scan({
            "one/base.py": base,
            "two/base.py": base.replace("a:", "b:"),
            "main.py": "from base import Base\nclass S(Base):\n    c: str = ''\n",
            "loop.py": "from loop2 import B\nclass A(B):\n    d: str = ''\n",
            "loop2.py": "from loop import A\nclass B(A):\n    e: str = ''\n",
        }), [("a", "one/base.py"), ("b", "two/base.py")])


if __name__ == "__main__":
    unittest.main()
