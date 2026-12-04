"""Train common-input persistence and LSTM baselines on TS-Zoo exported CSV."""
from __future__ import annotations
import argparse, hashlib, importlib.metadata, json, os, platform, random, shutil, subprocess, sys, traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import yaml
from torch import nn
from cesnet_preprocessing import normalize_frame, split_series, contiguous_windows, write_inspection


class DeltaLSTM(nn.Module):
    """Predict log-byte change from last input, so zero outputs equal persistence."""
    def __init__(self, n_features: int, hidden: int = 64, target_mean: float = 0., target_std: float = 1.):
        super().__init__()
        self.lstm = nn.LSTM(n_features, hidden, batch_first=True)
        self.head = nn.Linear(hidden, 1)
        self.target_mean, self.target_std = float(target_mean), float(target_std)
        nn.init.zeros_(self.head.weight); nn.init.zeros_(self.head.bias)
    def forward(self, x):
        z, _ = self.lstm(x)
        last_log_bytes = x[:, -1, 0] * self.target_std + self.target_mean
        return last_log_bytes + self.head(z[:, -1]).squeeze(-1)


def _git_commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "unavailable"


def _sha256(path):
    digest=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): digest.update(chunk)
    return digest.hexdigest()


def _seed(seed):
    random.seed(seed); np.random.seed(seed); torch.manual_seed(seed)
    if torch.cuda.is_available(): torch.cuda.manual_seed_all(seed)
    torch.use_deterministic_algorithms(True, warn_only=True)


def _to_windows(rows, mean, std):
    x = np.stack([r[3] for r in rows]).astype(np.float32)
    y = np.asarray([r[4] for r in rows], dtype=np.float32)
    # Features transform to log1p then train-only z-score; target is log1p bytes.
    x = np.log1p(np.maximum(x, 0))
    x = ((x - mean) / np.where(std < 1e-8, 1, std)).astype(np.float32)
    y = np.log1p(np.maximum(y, 0))
    return torch.from_numpy(x), torch.from_numpy(y)


def train_run(frame, config, seed, run_dir):
    _seed(seed)
    max_horizon_steps=max(config["horizons_minutes"])//10
    purge=config["window_steps"]+max_horizon_steps
    splits = split_series(frame, config["train_fraction"], config["validation_fraction"],purge_steps=purge,normalized=True)
    features, target = config["features"], config["target"]
    stride=config.get("train_window_stride",1)
    train_rows = contiguous_windows(splits["train"], features, target, config["window_steps"], 1, stride,normalized=True)
    if not train_rows: raise ValueError("No complete contiguous training windows")
    raw = np.log1p(np.maximum(np.concatenate([r[3] for r in train_rows], axis=0), 0))
    mean, std = raw.mean(axis=0), raw.std(axis=0)
    all_results=[]
    for horizon_min in config["horizons_minutes"]:
        step = horizon_min // 10
        if horizon_min % 10: raise ValueError(f"{horizon_min}m is not representable on native 10m grid")
        train = contiguous_windows(splits["train"], features, target, config["window_steps"], step, stride,normalized=True)
        eval_stride=config.get("evaluation_window_stride",1)
        val = contiguous_windows(splits["validation"], features, target, config["window_steps"], step, eval_stride,normalized=True)
        test = contiguous_windows(splits["test"], features, target, config["window_steps"], step, eval_stride,normalized=True)
        if not train or not val or not test: raise ValueError(f"Empty split windows for {horizon_min}m")
        xt, yt = _to_windows(train, mean, std); xv, yv = _to_windows(val, mean, std); xe, ye = _to_windows(test, mean, std)
        if features[0] != target: raise ValueError("The first feature must equal target for the persistence anchor")
        model=DeltaLSTM(len(features), config["hidden_size"], mean[0], std[0])
        opt=torch.optim.Adam(model.parameters(), lr=config["learning_rate"])
        loss=nn.L1Loss(); best=float("inf"); best_state=None; wait=0
        for epoch in range(config["epochs"]):
            model.train()
            for ids in torch.randperm(len(xt)).split(config["batch_size"]):
                opt.zero_grad(); pred=model(xt[ids]); l=loss(pred, yt[ids]); l.backward(); opt.step()
            model.eval()
            with torch.no_grad(): val_loss=float(loss(model(xv), yv))
            if val_loss < best:
                best=val_loss; best_state={k:v.detach().clone() for k,v in model.state_dict().items()}; wait=0
            else:
                wait += 1
                if wait >= config["patience"]: break
        if best_state is None: raise RuntimeError("Validation failed to produce a checkpoint")
        model.load_state_dict(best_state); model.eval()
        with torch.no_grad(): pred=model(xe).numpy()
        actual=ye.numpy()
        # Compare in log-byte scale by reconstructing the normalized target input.
        persistence=xe[:,-1,0].numpy()*std[0]+mean[0]
        # Target is feature n_bytes by config contract; inverse zscore is log1p(bytes).
        mae=float(np.mean(np.abs(pred-actual))); pmae=float(np.mean(np.abs(persistence-actual)))
        rows=[]
        for i,r in enumerate(test):
            rows.append({"ts_id":str(r[0]),"origin_utc":r[1].isoformat(),"target_utc":r[2].isoformat(),
                         "actual_log1p_bytes":float(actual[i]),"lstm_log1p_bytes":float(pred[i]),
                         "persistence_log1p_bytes":float(persistence[i]),
                         "actual_bytes":float(np.expm1(actual[i])),
                         "lstm_bytes":float(max(0.,np.expm1(pred[i]))),
                         "persistence_bytes":float(max(0.,np.expm1(persistence[i])))})
        pd.DataFrame(rows).to_csv(run_dir/f"predictions_{horizon_min}m_seed{seed}.csv",index=False)
        all_results.append({"source":"measured","n":len(test),"dataset":config["dataset"],"target":"log1p(n_bytes)",
                            "measurement":"bytes per 10-minute interval; not utilization","horizon_minutes":horizon_min,
                            "seed":seed,"lstm_mae_log1p_bytes":mae,"persistence_mae_log1p_bytes":pmae,
                            "early_stopped_epoch":epoch+1,"best_validation_mae_log1p_bytes":best})
    return all_results


def main():
    p=argparse.ArgumentParser(); p.add_argument("--config",default="../experiments/config/cesnet_timeseries24.yaml"); p.add_argument("--csv",required=True,help="TS-Zoo exported combined frame CSV"); p.add_argument("--series-list",help="Optional newline-separated fixed series IDs")
    args=p.parse_args(); config_path=Path(args.config)
    config=yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.suffix.lower() in {".yaml",".yml"} else json.loads(config_path.read_text(encoding="utf-8"))
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    outroot=Path(config["output_root"]); run_dir=outroot/f"cesnet_{config['dataset'].lower()}"/stamp; run_dir.mkdir(parents=True,exist_ok=False)
    shutil.copy2(config_path,run_dir/("configuration"+config_path.suffix))
    versions={}
    for package in ("cesnet-tszoo","torch","numpy","pandas","scipy","tables","scikit-learn"):
        try: versions[package]=importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError: versions[package]="not installed"
    metadata={"status":"running","source":"measured","git_commit":_git_commit(),"python":sys.version,"platform":platform.platform(),"cpu":platform.processor(),"logical_cpu_count":os.cpu_count(),"ram_bytes":_ram_bytes(),"library_versions":versions,"input_csv":str(Path(args.csv).resolve()),"parameters":config,"timestamp_utc":stamp}
    (run_dir/"metadata.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
    try:
        frame=normalize_frame(pd.read_csv(args.csv))
        inspection=write_inspection(frame,run_dir/"inspection.json")
        if args.series_list:
            chosen=set(Path(args.series_list).read_text(encoding="utf-8").splitlines())
            frame=frame[frame.ts_id.astype(str).isin(chosen)]
        else:
            ids=sorted(frame.ts_id.astype(str).unique())
            rng=np.random.default_rng(config["seed"])
            chosen=sorted(rng.choice(ids,min(len(ids),config["series_count"]),replace=False))
            frame=frame[frame.ts_id.astype(str).isin(chosen)]
        if frame.empty: raise ValueError("No records remain after applying the configured series sample")
        source_metadata=Path(args.csv).parent/"metadata.json"
        metadata.update({"input_csv_sha256":_sha256(args.csv),
                         "source_metadata":json.loads(source_metadata.read_text(encoding="utf-8")) if source_metadata.exists() else "unavailable",
                         "selected_series":sorted(frame.ts_id.astype(str).unique()),"inspection":inspection})
        (run_dir/"metadata.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
        all_results=[]
        for seed in config["seeds"]:
            try:
                seed_results=train_run(frame,config,seed,run_dir)
                all_results.extend(seed_results)
                pd.DataFrame(all_results).to_csv(run_dir/"metrics.csv",index=False)
            except BaseException as exc:
                with (run_dir/"run_log.jsonl").open("a",encoding="utf-8") as log:
                    log.write(json.dumps({"status":"aborted" if isinstance(exc,KeyboardInterrupt) else "failed","seed":seed,"error":repr(exc),"traceback":traceback.format_exc()})+"\n")
                raise
        metadata["status"]="complete"
        (run_dir/"metadata.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
        summary=Path(config["summary_root"]); summary.mkdir(parents=True,exist_ok=True)
        summary_path=summary/f"cesnet_{config['dataset'].lower()}_{stamp}.csv"
        if summary_path.exists(): raise FileExistsError(f"Refusing to overwrite {summary_path}")
        pd.DataFrame(all_results).to_csv(summary_path,index=False)
    except BaseException as exc:
        status="aborted" if isinstance(exc,KeyboardInterrupt) else "failed"
        metadata["status"]=status
        (run_dir/"metadata.json").write_text(json.dumps(metadata,indent=2,default=str)+"\n",encoding="utf-8")
        (run_dir/"failure.json").write_text(json.dumps({"status":status,"error":repr(exc),"traceback":traceback.format_exc(),"timestamp_utc":stamp,"parameters":config},indent=2)+"\n",encoding="utf-8")
        raise


def _ram_bytes():
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except ImportError:return None

if __name__=="__main__": main()
