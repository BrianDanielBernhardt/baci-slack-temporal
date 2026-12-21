"""Small reproducibility tests. No real BACI data required."""
from common import *

def edge(rows):
    return pd.DataFrame(rows,columns=["source","hs6","weight"])

def main():
    a=edge([(1,"270900",60),(2,"270900",30)])
    b=edge([(1,"270900",30),(3,"270900",30)])
    t=Transition(a,b); phi,d=t.shapley()
    # Manuscript illustrative example
    np.testing.assert_allclose(phi[:,0],[-.3968253968254,.1984126984127,.4365079365079],atol=1e-10)
    np.testing.assert_allclose(d[0],.238095238095238,atol=1e-10)
    np.testing.assert_allclose(phi[:,0],-phi[:,-1]/THETA,atol=1e-10)
    a=edge([(1,"270900",50),(2,"270900",25),(3,"270900",10),(2,"271111",18),(3,"271111",8),(4,"271111",4)])
    b=edge([(1,"270900",75),(2,"270900",15),(3,"270900",12),(2,"271111",5),(3,"271111",25),(5,"271111",6)])
    t=Transition(a,b); rng=np.random.default_rng(42)
    for _ in range(10):
        w=t.randomized(rng)
        np.testing.assert_array_equal(w>0,t.w1>0)
        np.testing.assert_array_equal(w[t.entries],t.w1[t.entries])
        np.testing.assert_allclose(np.bincount(t.t,w),np.bincount(t.t,t.w1))
        p,d=t.shapley(w)
        np.testing.assert_allclose(p.sum(axis=0),d,atol=1e-10)
        np.testing.assert_allclose(p[:,0],-p[:,-1]/THETA,atol=1e-10)
    e=Transition(a,b,[1])
    v=annual(a,[1]); v0=annual(a)
    assert v["min_slack"]>=v0["min_slack"]
    assert v["p_piv"]==v0["p_piv"] and v["p_edge"]==v0["p_edge"]
    print("All engine tests passed.")
if __name__=="__main__": main()
