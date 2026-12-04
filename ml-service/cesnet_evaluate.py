"""Aggregate measured CESNET prediction files; refuses to invent absent runs."""
from __future__ import annotations
import argparse, hashlib, importlib.metadata, json, math, os, platform, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import t, wilcoxon


def mean_ci(values):
    x=np.asarray(values,dtype=float); n=len(x)
    if not n: return {"mean":None,"std":None,"ci95_low":None,"ci95_high":None,"n":0}
    mean=float(x.mean()); sd=float(x.std(ddof=1)) if n>1 else 0.
    margin=float(t.ppf(.975,n-1)*sd/math.sqrt(n)) if n>1 else None
    return {"mean":mean,"std":sd,"ci95_low":mean-margin if margin is not None else None,
            "ci95_high":mean+margin if margin is not None else None,"n":n}


def holm(p_values):
    m=len(p_values); order=np.argsort(p_values); adjusted=np.empty(m); running=0.
    for rank,index in enumerate(order):
        running=max(running,(m-rank)*float(p_values[index])); adjusted[index]=min(1.,running)
    return adjusted.tolist()


def git_commit():
    try: return subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    except Exception: return "unavailable"


def ram_bytes():
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except ImportError: return None


def main():
    p=argparse.ArgumentParser(); p.add_argument("--run-dir",required=True); p.add_argument("--summary-dir",default="../results/summary")
    args=p.parse_args(); root=Path(args.run_dir)
    files=sorted(root.glob("predictions_*m_seed*.csv"))
    if not files:
        print("not run: no CESNET prediction files found"); raise SystemExit(2)
    parts=[]
    for f in files:
        frame=pd.read_csv(f)
        if not {"ts_id","actual_bytes","lstm_bytes","persistence_bytes"}.issubset(frame.columns):
            raise ValueError(f"Prediction schema invalid: {f}")
        stem=f.stem.split("_"); horizon=int(stem[1][:-1]); seed=int(stem[2][4:])
        frame["horizon_minutes"]=horizon; frame["seed"]=seed; parts.append(frame)
    data=pd.concat(parts,ignore_index=True)
    if not len(data): print("not run: prediction files are empty"); raise SystemExit(2)
    records=[]
    for (h,seed),g in data.groupby(["horizon_minutes","seed"],sort=True):
        for model,col in (("lstm","lstm_bytes"),("persistence","persistence_bytes")):
            err=g[col]-g.actual_bytes
            records.append({"source":"measured","n":int(len(g)),"dataset":"TimeSeries24",
                            "target":"n_bytes per 10-minute interval","horizon_minutes":int(h),"seed":int(seed),
                            "model":model,"mae_bytes":float(err.abs().mean()),
                            "rmse_bytes":float(np.sqrt(np.mean(err**2))),
                            "smape_percent":float((200*err.abs()/(g[col].abs()+g.actual_bytes.abs()).replace(0,np.nan)).mean())})
    scores=pd.DataFrame(records)
    summaries=[]
    for (h,model),g in scores.groupby(["horizon_minutes","model"],sort=True):
        for metric in ("mae_bytes","rmse_bytes","smape_percent"):
            stats=mean_ci(g[metric].dropna())
            n_seed_runs=stats.pop("n")
            n_obs=int(data[data.horizon_minutes==h].shape[0])
            summaries.append({"source":"measured","n":n_obs,"n_seed_runs":n_seed_runs,
                              "dataset":"TimeSeries24","horizon_minutes":int(h),"model":model,
                              "metric":metric,**stats})
    paired=[]
    for h,g in data.groupby("horizon_minutes",sort=True):
        by_id=g.groupby("ts_id")[["lstm_bytes","persistence_bytes","actual_bytes"]].apply(
            lambda x: pd.Series({"lstm_mae":(x.lstm_bytes-x.actual_bytes).abs().mean(),
                                 "persistence_mae":(x.persistence_bytes-x.actual_bytes).abs().mean()}),include_groups=False)
        if len(by_id)<2: raise ValueError(f"Paired Wilcoxon requires >=2 series; got {len(by_id)} for horizon {h}")
        diff=by_id.lstm_mae-by_id.persistence_mae
        test=wilcoxon(by_id.lstm_mae,by_id.persistence_mae,zero_method="wilcox",alternative="two-sided",method="auto")
        paired.append({"horizon_minutes":int(h),"n_pairs":int(len(by_id)),"n_test_observations":int(len(g)),"p_raw":float(test.pvalue),
                       "wilcoxon_statistic":float(test.statistic),"mean_paired_mae_difference_bytes":float(diff.mean()),
                       "paired_cohen_dz":float(diff.mean()/diff.std(ddof=1)) if diff.std(ddof=1)>0 else 0.})
    if paired:
        adjusted=holm([x["p_raw"] for x in paired])
        for row,padj in zip(paired,adjusted): row["p_holm"] = padj
    stamp=root.name; generated=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out=Path(args.summary_dir); out.mkdir(parents=True,exist_ok=True)
    summary_path=out/f"cesnet_TimeSeries24_summary_{stamp}_{generated}.csv"
    paired_path=root/f"paired_tests_{generated}.json"
    seed_path=root/f"seed_metrics_{generated}.csv"
    evaluation_metadata_path=root/f"evaluation_metadata_{generated}.json"
    if any(pth.exists() for pth in (summary_path,paired_path,seed_path,evaluation_metadata_path)):
        raise FileExistsError("Refusing to overwrite an existing evaluation artifact")
    pd.DataFrame(summaries).to_csv(summary_path,index=False)
    paired_path.write_text(json.dumps(paired,indent=2)+"\n",encoding="utf-8")
    scores.to_csv(seed_path,index=False)
    versions={}
    for package in ("pandas","numpy","scipy"):
        try: versions[package]=importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError: versions[package]="not installed"
    evaluation_metadata={"status":"complete","source":"measured","n":int(len(data)),
                         "git_commit":git_commit(),"python":sys.version,"platform":platform.platform(),
                         "cpu":platform.processor(),"logical_cpu_count":os.cpu_count(),"ram_bytes":ram_bytes(),
                         "library_versions":versions,"run_directory":str(root),"horizons_minutes":sorted(data.horizon_minutes.unique().tolist()),
                         "paired_unit":"institution id; MAE averaged over the five registered seeds and all valid test windows",
                         "multiple_comparison":"Holm correction across the three horizon-wise Wilcoxon tests",
                         "summary_csv":str(summary_path),"paired_tests_json":str(paired_path),"seed_metrics_csv":str(seed_path),"timestamp_utc":generated}
    evaluation_metadata_path.write_text(json.dumps(evaluation_metadata,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"source":"measured","n":int(len(data)),"summary":str(summary_path),"paired_tests_path":str(paired_path),"paired_tests":paired},indent=2))

if __name__=="__main__": main()
