"""Acquire a reproducible CESNET institution subset through official TS-Zoo."""
from __future__ import annotations
import argparse, hashlib, importlib.metadata, json, os, platform, shutil, subprocess, sys, traceback
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import numpy as np
import yaml


def git_commit():
    try: return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception: return "unavailable"


def sha256(path):
    digest=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): digest.update(chunk)
    return digest.hexdigest()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",default="../experiments/config/cesnet_timeseries24.yaml")
    args=p.parse_args(); config=yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) if Path(args.config).suffix.lower() in {".yaml",".yml"} else json.loads(Path(args.config).read_text(encoding="utf-8"))
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out=Path(config["output_root"])/f"cesnet_{config['dataset'].lower()}"/stamp
    out.mkdir(parents=True,exist_ok=False)
    shutil.copy2(args.config,out/("configuration"+Path(args.config).suffix))
    metadata={"status":"running","timestamp_utc":stamp,"git_commit":git_commit(),
              "python":sys.version,"platform":platform.platform(),"cpu":platform.processor(),
              "cpu_count":os.cpu_count(),"parameters":config}
    try:
        from cesnet_tszoo.datasets import CESNET_TimeSeries24
        from cesnet_tszoo.configs import TimeBasedConfig
        from cesnet_tszoo.utils.enums import TimeFormat
        package_versions={}
        for name in ("cesnet-tszoo","numpy","pandas","torch","tables","scikit-learn"):
            try: package_versions[name]=importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError: package_versions[name]="not installed"
        metadata["library_versions"]=package_versions
        if config["dataset"] != "TimeSeries24":
            raise ValueError("Installed pinned cesnet-tszoo 2.2.0 supports TimeSeries24; use a separately pinned loader for TimeSeries26")
        data_root=Path(config["data_root"]).resolve()
        ds=CESNET_TimeSeries24.get_dataset(str(data_root),source_type="institutions",
                                           aggregation="10_minutes",dataset_type="time_based",
                                           check_errors=True)
        metric_features=tuple(config["features"])
        cfg=TimeBasedConfig(ts_ids=config["series_count"],features_to_take=list(metric_features),
                            default_values=None,fill_missing_with=None,transform_with=None,
                            handle_anomalies_with=None,include_time=True,include_ts_id=True,
                            time_format=TimeFormat.ID_TIME,all_workers=0,init_workers=0,
                            random_state=config["seed"],nan_threshold=1.0)
        ds.set_dataset_config_and_initialize(cfg,display_config_details=None,workers=0)
        frame=ds.get_all_df(workers=0,as_single_dataframe=True)
        mapping={ds.metadata.ts_id_name:"ts_id"}
        frame=frame.rename(columns=mapping)
        required={"ts_id","id_time",*metric_features}
        if not required.issubset(frame.columns):
            raise ValueError(f"Unexpected TS-Zoo export schema {list(frame.columns)}; expected at least {sorted(required)}")
        frame=frame[["ts_id","id_time",*metric_features]].copy()
        frame["ts_id"]=frame.ts_id.astype(str)
        time_ids=pd.to_numeric(frame.id_time,errors="raise").astype(np.int64).to_numpy()
        epoch_seconds=ds.metadata.time_indices["time"][time_ids]
        frame["id_time"]=pd.to_datetime(epoch_seconds,unit="s",utc=True).astype(str)
        frame.to_csv(out/"cesnet_institutions_10m.csv",index=False)
        metadata.update({"status":"complete","source":"measured","n":int(len(frame)),
                         "selected_series":sorted(frame.ts_id.unique().tolist()),
                         "columns":list(frame.columns),"csv":"cesnet_institutions_10m.csv",
                         "dataset_path":str(ds.metadata.dataset_path),
                         "dataset_sha256":sha256(ds.metadata.dataset_path),
                         "export_sha256":sha256(out/"cesnet_institutions_10m.csv"),
                         "citation_doi":"10.1038/s41597-025-04603-x"})
        try:
            import psutil
            metadata["ram_bytes"]=int(psutil.virtual_memory().total)
        except ImportError: metadata["ram_bytes"]=None
        (out/"metadata.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
        print(out/"cesnet_institutions_10m.csv")
    except BaseException as exc:
        metadata.update({"status":"failed","error":repr(exc),"traceback":traceback.format_exc()})
        (out/"failure.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
        raise

if __name__=="__main__": main()
