"""Minimum exporter persistence, bottom-tail indicators, case-exclusion checks."""
from common import *

def main(args):
    out=args.out/"02_extreme_exporters"; out.mkdir(parents=True,exist_ok=True)
    edges=load_edges(args); names=countries(args)
    excluded={"Metals/minerals":(324,),"Chemicals":(152,)}
    # Verify country identities against official codebook where available.
    for sec,(code,) in excluded.items():
        expected="Guinea" if code==324 else "Chile"
        if expected.casefold() not in str(names.get(code,"")).casefold():
            raise ValueError(f"Unexpected country label for {code}: {names.get(code)}")
    rows=[]; tails=[]; changes=[]
    for sec in SECTORS:
        last=None; lastset=None
        for y in YEARS:
            e=edges[y][edges[y].sector==sec]
            s,sl=pd.factorize(e.source); t,tl=pd.factorize(e.hs6)
            w=e.weight.to_numpy(float)
            D=np.bincount(s,w/np.bincount(s,w)[s]*w/np.bincount(t,w)[t])
            x=(1-D)/THETA
            ranking=pd.DataFrame({"source":sl,"slack":x,"dominance":D}).sort_values(["slack","source"])
            ranking["rank"]=np.arange(1,len(ranking)+1)
            ranking["name"]=ranking.source.map(names).fillna(ranking.source.astype(str))
            first=ranking.iloc[0]; currentset=set(ranking.loc[np.isclose(ranking.slack,first.slack,atol=1e-12,rtol=0),"source"])
            current=int(first.source)
            rows.append(dict(sector=sec,year=y,min_source=current,name=first["name"],min_slack=first.slack,
                             dominance=first.dominance,n_tied_min=len(currentset),
                             tied_codes=";".join(map(str,sorted(currentset)))))
            if last is not None:
                changes.append(dict(sector=sec,from_year=y-1,to_year=y,previous_source=last,
                                    current_source=current,representative_changed=last!=current,
                                    minimum_sets_disjoint=lastset.isdisjoint(currentset)))
            last=current; lastset=currentset
            for _,r in ranking.head(5).iterrows(): tails.append(dict(sector=sec,year=y,**r.to_dict()))
    r=pd.DataFrame(rows); c=pd.DataFrame(changes)
    save(r,out/"minimum_exporter_by_year.csv"); save(c,out/"minimum_exporter_transitions.csv")
    save(c.groupby("sector").agg(n_transitions=("to_year","size"),n_representative_changes=("representative_changed","sum"),
                                 n_disjoint_minima=("minimum_sets_disjoint","sum")).reset_index(),out/"minimum_exporter_persistence.csv")
    save(pd.DataFrame(tails),out/"bottom_five_exporters.csv")
    base=decomposition(edges,"baseline")
    verify_baseline(base,out)
    case=decomposition(edges,"exclude_cases_from_ranking",excluded)
    # The excluded exporters retain all their links. Only minimum/bottom-tail outputs
    # (and max dominance) are affected; no claim of an actual country removal.
    combined=pd.concat([base,case],ignore_index=True)
    save(combined,out/"shapley_transitions.csv"); sh=shares(combined); save(sh,out/"contribution_shares.csv")
    save(shares(combined,("scenario","sector","metric")),out/"sector_shares.csv")
    plot_bars(sh,out/"lower_tail_comparison",["min_slack","bottom3_slack","bottom5_slack"],"Sensitivity of the lower Slack tail")
    # Identity map (text cells; colors indicate Slack).
    q=r.pivot(index="sector",columns="year",values="min_slack").reindex(SECTORS)
    n=r.pivot(index="sector",columns="year",values="name").reindex(SECTORS)
    fig,ax=plt.subplots(figsize=(13,5)); im=ax.imshow(q.values,aspect="auto",cmap="YlGnBu_r")
    ax.set_xticks(range(len(YEARS)),YEARS); ax.set_yticks(range(len(SECTORS)),SECTORS)
    for i,sec in enumerate(SECTORS):
        for j,y in enumerate(YEARS):
            ax.text(j,i,str(n.loc[sec,y])[:17]+f"\n{q.loc[sec,y]:.2f}",ha="center",va="center",fontsize=7,
                    color="white" if im.norm(q.loc[sec,y])<.28 else "black")
    fig.colorbar(im,ax=ax,label="Minimum Slack"); fig.tight_layout()
    for ext in ("pdf","png"): fig.savefig(out/f"minimum_exporter_heatmap.{ext}",dpi=220)
    plt.close(fig)
    # 2024 common-link endpoint contrast, not a tautological 100% reweighting Shapley share.
    rows=[]
    for sec in SECTORS:
        a=edges[2023].query("sector == @sec"); b=edges[2024].query("sector == @sec")
        common=a[KEYS].merge(b[KEYS],on=KEYS)
        for label,aa,bb in [("all_links",a,b),("common_links",a.merge(common,on=KEYS),b.merge(common,on=KEYS))]:
            x=annual(aa); z=annual(bb)
            for m in METRICS[:4]: rows.append(dict(sector=sec,scenario=label,metric=m,value_2023=x[m],
                                                 value_2024=z[m],change=z[m]-x[m],n_links_2023=len(aa),n_links_2024=len(bb)))
    save(pd.DataFrame(rows),out/"2024_common_links.csv")
    print(sh[sh.metric.isin(["min_slack","bottom3_slack","bottom5_slack"])].to_string(index=False),flush=True)

if __name__=="__main__": main(parser(__doc__).parse_args())
