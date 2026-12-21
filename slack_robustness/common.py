"""Shared engine, compatible with baci-slack-temporal/reproduce.ipynb."""
from pathlib import Path
import argparse, itertools, os, json
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

YEARS = tuple(range(2017, 2025))
SECTORS = ("Energy","Agri-food","Chemicals","Metals/minerals","Machinery/electronics","Transport")
CHAPTER = {**{c:"Agri-food" for c in range(1,25)}, 27:"Energy",
           **{c:"Chemicals" for c in range(28,39)},
           **{c:"Metals/minerals" for c in [25,26,*range(72,84)]},
           84:"Machinery/electronics", 85:"Machinery/electronics",
           **{c:"Transport" for c in range(86,90)}}
METRICS = ("min_slack","q05_slack","p_piv","p_edge","bottom3_slack","bottom5_slack","max_dominance")
OPS = ("exit","reweighting","entry")
KEYS = ["source","hs6"]
THETA = .7
# Rows: weights of each of the eight coalitions for operation k.
COEF = np.zeros((3,8))
for order in itertools.permutations(range(3)):
    mask=0
    for k in order:
        new=mask | (1<<k)
        COEF[k,new]+=1/6
        COEF[k,mask]-=1/6
        mask=new

def parser(desc):
    p=argparse.ArgumentParser(description=desc)
    out=Path(os.environ.get("SLACK_OUTPUT_DIR","outputs"))
    p.add_argument("--data-dir",type=Path,default=Path(os.environ.get("BACI_DATA_DIR","data")))
    p.add_argument("--cache-dir",type=Path,default=Path(os.environ.get("BACI_CACHE_DIR",str(out/"cache"/"HS17_V202601"))))
    p.add_argument("--out",type=Path,default=out/"robustness")
    return p

def load_edges(args):
    cache=args.cache_dir.expanduser()
    data=args.data_dir.expanduser()
    cache.mkdir(parents=True,exist_ok=True)
    ans={}
    for y in YEARS:
        path=cache/f"edges_{y}.csv.gz"
        if path.exists():
            e=pd.read_csv(path,dtype={"hs6":str})
        else:
            raw=data/f"BACI_HS17_Y{y}_V202601.csv"
            if not raw.exists():
                raise FileNotFoundError(f"Missing {path} and {raw}. Check --cache-dir / --data-dir.")
            print(f"Aggregating raw {y} (one-time)",flush=True)
            parts=[]
            for ch in pd.read_csv(raw,usecols=["i","k","v","q"],dtype={"k":str},chunksize=1_000_000):
                ch["v"]=pd.to_numeric(ch.v,errors="coerce")
                ch["q"]=pd.to_numeric(ch.q,errors="coerce")
                ch=ch.dropna(subset=["i","k","v"])
                ch=ch[ch.v>0].copy()
                ch["hs6"]=ch.k.str.strip().str.zfill(6)
                ch["sector"]=ch.hs6.str[:2].astype(int).map(CHAPTER)
                ch=ch.dropna(subset=["sector"])
                ch["v_q"]=ch.v.where(ch.q>0,0.)
                ch["q"]=ch.q.where(ch.q>0,0.)
                parts.append(ch.groupby(["i","sector","hs6"],as_index=False)[["v","q","v_q"]].sum())
            e=(pd.concat(parts).groupby(["i","sector","hs6"],as_index=False)[["v","q","v_q"]].sum()
               .rename(columns={"i":"source","v":"weight"}))
            e.to_csv(path,index=False)
        required={"source","hs6","sector","weight","q","v_q"}
        if not required.issubset(e.columns):
            raise ValueError(f"{path}: missing columns {required-set(e.columns)}")
        e=e[list(["source","hs6","sector","weight","q","v_q"])].copy()
        e["source"]=pd.to_numeric(e.source,errors="raise").astype(int)
        e["hs6"]=e.hs6.str.zfill(6)
        if (e.duplicated(KEYS).any() or not e.hs6.str.fullmatch(r"[0-9]{6}").all()
            or not np.isfinite(e[["weight","q","v_q"]]).all().all()
            or not (e.weight>0).all() or not (e.q>=0).all()
            or not (e.v_q>=0).all() or not (e.v_q<=e.weight+1e-8*np.maximum(e.weight,1)).all()
            or not e.hs6.str[:2].astype(int).map(CHAPTER).eq(e.sector).all()
            or set(e.sector)!=set(SECTORS)):
            raise ValueError(f"Invalid annual network: {path}")
        ans[y]=e
        print(f"Loaded {y}: {len(e):,} edges",flush=True)
    return ans

def countries(args):
    p=args.data_dir.expanduser()/"country_codes_V202601.csv"
    if p.exists():
        d=pd.read_csv(p)
        return dict(zip(d.country_code.astype(int),d.country_name))
    # BACI uses ISO numerical 324 (Guinea) and 152 (Chile); allow labels as codes.
    return {324:"Guinea",152:"Chile"}

def matched(e):
    return e[(e.q>0)&(e.v_q>=.95*e.weight)].copy()

def values(s,t,w,ns,nt,eligible=None):
    """Inactive nodes dropped, including at counterfactual intermediate states."""
    good=w>0
    if not good.any():
        return np.full(len(METRICS),np.nan)
    w=w[good]; s=s[good]; t=t[good]
    T=np.bincount(t,w,minlength=nt); S=np.bincount(s,w,minlength=ns)
    alpha=w/T[t]
    D=np.bincount(s,(w/S[s])*alpha,minlength=ns)
    x=(1.-D[S>0])/THETA
    candidate=(S>0) if eligible is None else ((S>0)&eligible)
    xc=(1.-D[candidate])/THETA
    if not len(xc):
        return np.array([np.nan,np.quantile(x,.05),np.mean(x<1),np.mean(alpha>1-THETA),np.nan,np.nan,np.nan])
    xs=np.sort(xc)
    return np.array([xs[0],np.quantile(x,.05),np.mean(x<1),np.mean(alpha>1-THETA),
                     xs[:3].mean(),xs[:5].mean(),D[candidate].max()])

def annual(e,exclude=()):
    s,sl=pd.factorize(e.source); t,tl=pd.factorize(e.hs6)
    return dict(zip(METRICS,values(s,t,e.weight.to_numpy(float),len(sl),len(tl),~np.isin(sl,exclude))))

class Transition:
    def __init__(self,a,b,exclude=()):
        z=a[KEYS+["weight"]].merge(b[KEYS+["weight"]],on=KEYS,how="outer",
                                   suffixes=("_0","_1"),validate="one_to_one").fillna(0)
        self.s,self.sl=pd.factorize(z.source); self.t,self.tl=pd.factorize(z.hs6)
        self.ns,self.nt=len(self.sl),len(self.tl)
        self.eligible=~np.isin(self.sl,exclude)
        self.w0=z.weight_0.to_numpy(float); self.w1=z.weight_1.to_numpy(float)
        self.both=(self.w0>0)&(self.w1>0)
        self.exits=(self.w0>0)&~self.both
        self.entries=(self.w1>0)&~self.both
        self.pi=np.flatnonzero(self.both)
        self.pt=self.t[self.pi]
        self.sorted=np.argsort(self.pt,kind="stable")
        self.growth=self.w1[self.pi]/self.w0[self.pi]
        self.target_persistent=np.bincount(self.pt,self.w1[self.pi],minlength=self.nt)
        self.fixed={}
        for mask in (0,1,4,5):
            self.fixed[mask]=self.evaluate(mask,self.w1)
    def evaluate(self,mask,w1):
        w=self.w0.copy()
        if mask&1: w[self.exits]=0
        if mask&2: w[self.both]=w1[self.both]
        if mask&4: w[self.entries]=w1[self.entries]
        return values(self.s,self.t,w,self.ns,self.nt,self.eligible)
    def shapley(self,w1=None):
        w1=self.w1 if w1 is None else w1
        vals=np.stack([self.fixed[m] if m in self.fixed else self.evaluate(m,w1) for m in range(8)])
        phi=COEF@vals
        d=vals[7]-vals[0]
        if not np.allclose(phi.sum(axis=0),d,atol=1e-10,equal_nan=True):
            raise AssertionError("Shapley efficiency failed")
        return phi,d
    def randomized(self,rng):
        # Shuffle growth factors within products and restore each product's observed
        # persistent value total. Keep entry values and exits exactly as observed.
        if not len(self.pi): return self.w1.copy()
        perm=np.lexsort((rng.random(len(self.pi)),self.pt))
        g=np.empty(len(self.pi)); g[self.sorted]=self.growth[perm]
        w=self.w0[self.pi]*g
        totals=np.bincount(self.pt,w,minlength=self.nt)
        w*=self.target_persistent[self.pt]/totals[self.pt]
        x=self.w1.copy(); x[self.pi]=w
        assert np.allclose(np.bincount(self.pt,w,minlength=self.nt),self.target_persistent)
        return x

def row_records(tr,sector,y,scenario):
    phi,d=tr.shapley()
    return [dict(scenario=scenario,sector=sector,from_year=y-1,to_year=y,metric=m,
                 **dict(zip(OPS,phi[:,j])),total=d[j])
            for j,m in enumerate(METRICS)]

def decomposition(edges,scenario,exclusion=None):
    rows=[]
    for sec in SECTORS:
        e={y:edges[y][edges[y].sector==sec] for y in YEARS}
        for y in YEARS[1:]:
            tr=Transition(e[y-1],e[y],(exclusion or {}).get(sec,()))
            rows.extend(row_records(tr,sec,y,scenario))
    return pd.DataFrame(rows)

def shares(df,by=("scenario","metric")):
    # If any operation undefined, exclude the entire metric-transition, not just one operation.
    d=df.dropna(subset=list(OPS))
    a=d.groupby(list(by))[list(OPS)].agg(lambda x:x.abs().sum())
    denom=a.sum(axis=1)
    o=100*a.div(denom.replace(0,np.nan),axis=0)
    o["absolute_contribution_sum"]=denom
    o["n_transitions"]=d.groupby(list(by)).size()
    return o.reset_index()

def save(df,path):
    path.parent.mkdir(parents=True,exist_ok=True)
    df.to_csv(path,index=False,float_format="%.12g")

def plot_bars(df,path,metrics,label):
    sub=df[df.metric.isin(metrics)].pivot(index="metric",columns="scenario",values="reweighting").reindex(metrics)
    ax=sub.plot.bar(figsize=(10,5),rot=0,color=["#2a6f97","#d78c43","#75a89a","#8e78af"][:len(sub.columns)])
    ax.set_ylabel("Absolute reweighting contribution (%)"); ax.set_xlabel("")
    ax.set_ylim(0,105); ax.set_title(label); ax.legend(fontsize=8,loc="best")
    ax.figure.tight_layout(); path.parent.mkdir(parents=True,exist_ok=True)
    ax.figure.savefig(path.with_suffix(".png"),dpi=220); ax.figure.savefig(path.with_suffix(".pdf")); plt.close(ax.figure)

def verify_baseline(df,out):
    expected={"min_slack":93.5,"q05_slack":74.6,"p_piv":78.9,"p_edge":15.2}
    s=shares(df).set_index("metric")
    check=pd.DataFrame([{"metric":m,"paper_pct":v,"computed_pct":s.loc[m,"reweighting"],
                         "matches_paper_rounding":abs(s.loc[m,"reweighting"]-v)<=.051} for m,v in expected.items()])
    save(check,out/"baseline_validation.csv")
    if not check.matches_paper_rounding.all():
        print("WARNING: baseline differs from manuscript; inspect baseline_validation.csv before interpreting.",flush=True)
    return check
