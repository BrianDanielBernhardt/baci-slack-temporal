"""Run all three studies and zip only the generated results."""
import subprocess,sys,zipfile
from common import parser
from pathlib import Path
if __name__=="__main__":
    p=parser(__doc__)
    p.add_argument("--reps",type=int,default=499)
    p.add_argument("--seed",type=int,default=20261221)
    a=p.parse_args()
    base=Path(__file__).resolve().parent
    a.out=a.out.expanduser().resolve()
    for name in ("robustness_constant_unit_values.py","robustness_extreme_exporters.py","robustness_shapley_sensitivity.py"):
        command=[sys.executable,str(base/name),"--data-dir",str(a.data_dir.expanduser()),"--cache-dir",str(a.cache_dir.expanduser()),"--out",str(a.out)]
        if name.startswith("robustness_shapley"): command += ["--reps",str(a.reps),"--seed",str(a.seed)]
        subprocess.run(command,check=True)
    archive=a.out.parent/"slack_robustness_results.zip"
    with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(a.out.rglob("*")):
            if path.is_file() and path.suffix in (".csv",".pdf",".png",".json"): z.write(path,path.relative_to(a.out.parent))
    print("Upload this results archive:",archive)
