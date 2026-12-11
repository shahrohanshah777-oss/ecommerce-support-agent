"""The deployed image's pins must not drift from requirements.txt (the source of truth)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEFT_OUT = {"sentence-transformers", "pytest"}  # see the header of deploy/requirements-deploy.txt


def pins(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "==" in line:
            name, version = line.split("==")
            out[name.split("[")[0].strip().lower().replace("_", "-")] = version.strip()
    return out


def test_deploy_pins_match_requirements_txt():
    dev, deploy = pins(ROOT / "requirements.txt"), pins(ROOT / "deploy" / "requirements-deploy.txt")
    assert set(dev) - LEFT_OUT <= set(deploy), "a requirements.txt package is missing from the deploy pins"
    assert {k: dev[k] for k in dev if k in deploy} == {k: deploy[k] for k in dev if k in deploy}
    assert not (LEFT_OUT & set(deploy))


def test_constraints_agree_with_deploy_pins():
    deploy, constraints = pins(ROOT / "deploy" / "requirements-deploy.txt"), pins(ROOT / "deploy" / "constraints-deploy.txt")
    assert {k: constraints[k] for k in deploy} == deploy
    assert "torch" not in constraints and "sentence-transformers" not in constraints
