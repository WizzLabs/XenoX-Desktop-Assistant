"""Generate a private dependency review inventory from the build interpreter."""
from importlib import metadata
from pathlib import Path
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]


def inventory():
    pending = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf8").splitlines():
        spec = line.partition("#")[0].strip()
        if spec:
            req = Requirement(spec)
            if not req.marker or req.marker.evaluate():
                pending.append(("requirements.txt", req))
    pending.append(("build", Requirement("pyinstaller")))
    seen = set()
    rows = {}
    while pending:
        parent, requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            rows[name] = ("missing", "review", "missing", parent)
            continue
        info = dist.metadata
        license_name = info.get("License-Expression") or info.get("License") or ""
        if not license_name or len(license_name) > 100 or "\n" in license_name:
            license_name = ", ".join(c.split(" :: ")[-1] for c in info.get_all("Classifier", [])
                                     if c.startswith("License ::")) or "review"
        status = "check" if dist.version not in requirement.specifier else "present"
        if name not in rows or status == "check":
            rows[name] = (dist.version, license_name, status, parent)
        for extra in {""} | requirement.extras:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for raw in dist.requires or ():
                dependency = Requirement(raw)
                if not dependency.marker or dependency.marker.evaluate({"extra": extra}):
                    pending.append((name, dependency))
    return rows


if __name__ == "__main__":
    import csv
    rows = inventory()
    path = ROOT / "build" / "dependency-review.csv"
    path.parent.mkdir(exist_ok=True)
    with path.open("w", encoding="utf8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["Distribution", "Version", "Declared license", "Requirement", "Example source"])
        for name, row in sorted(rows.items()):
            writer.writerow([name, *row])
    print(len(rows), "distributions referenced. Metadata only, not redistribution clearance.")
    for name, (version, license_name, status, parent) in sorted(rows.items()):
        if status != "present":
            print(name, version, status, parent)

