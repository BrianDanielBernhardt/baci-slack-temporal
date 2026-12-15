# Temporal Dynamics of Slack-Based Fragility in International Trade Networks

**Link Turnover versus Weight Reallocation**

Replication code accompanying the research manuscript by Brian Daniel Bernhardt and Mario Rosario Guarracino.

This repository constructs annual weighted exporter–product networks from CEPII BACI HS17 (2017–2024, release V202601). It studies quota-based Slack and pivotality, separates the intensive and extensive margins using a Shapley decomposition, and compares Slack with conventional concentration measures. It also examines sensitivity to quotas, minimum trade values, the last observation year, and the use of physical quantities.

## Repository contents

| Path | Description |
|---|---|
| `reproduce.ipynb` | Complete analysis in execution order, suitable for Google Colab or local Jupyter |
| `requirements.txt` | Versions of the main analysis and notebook dependencies used for the validation |
| `data/README.md` | BACI acquisition instructions and expected input layout |
| `reference_outputs/figures/` | Five empirical figures, in PDF and PNG |
| `reference_outputs/tables/` | Five empirical tables in CSV and LaTeX tabular format |
| `reference_outputs/results/` | Reference numerical results, including the 504 Shapley contributions and 144 baseline/cutoff observations |
| `verify_results.py` | Compares newly generated result CSVs and tables against the reference outputs |
| `CITATION.cff` | Citation metadata for the replication code |

The original data, annual caches and generated working files are intentionally excluded. The illustrative TikZ network and toy-example table in the manuscript are typeset in LaTeX and are not among the five empirical figures and tables generated here. The optional geographic map is not part of this replication package.

## 1. Data

Download **HS17, release V202601**, from the [CEPII BACI database](https://www.cepii.fr/cepii/en/bdd_modele/bdd_modele_item.asp?id=37). Extract the eight annual CSVs (2017–2024) and the official `country_codes_V202601.csv` into `data/`, or another directory of your choice. See [data/README.md](data/README.md) for the exact filenames.

Use the specified release, not a more recent one: revised observations can change the results. BACI trade values are in thousands of US dollars and quantities in metric tons. The official BACI documentation and terms of use apply to the underlying data. Please cite Gaulier and Zignago (2010), *BACI: International Trade Database at the Product-Level. The 1994–2007 Version*, CEPII Working Paper 2010-23, and identify release V202601 when using these data.

## 2. Run in Google Colab

1. Open [Google Colab](https://colab.research.google.com/), select **File → Open notebook → GitHub** and enter this repository's URL, or upload `reproduce.ipynb` directly.
2. If the BACI files are on Google Drive, set `USE_GOOGLE_DRIVE = True` in the configuration cell and edit `default_data_dir` to the directory containing the extracted annual CSVs and country codebook. Edit `default_output_dir` if desired. Otherwise, make the files available in the Colab working directory under `data/` and keep `USE_GOOGLE_DRIVE = False`.
3. Run all cells in order. Colab commonly provides the numerical packages already; the tested package versions are listed in `requirements.txt`. If needed, install the requirements in your runtime before executing the notebook.
4. The last cell creates `ORF_revised_figures_and_tables.zip` under the configured output directory. Set `DOWNLOAD_IN_COLAB = True` there if you want to download it automatically.

## 3. Run locally

From the repository root, using Python 3.13 (the validation environment used Python 3.13.5):

```bash
python -m venv .venv
source .venv/bin/activate  # macOS/Linux
python -m pip install -r requirements.txt
jupyter lab
```

Open `reproduce.ipynb` and run all cells. For a non-interactive run instead:

```bash
mkdir -p outputs
jupyter nbconvert --to notebook --execute reproduce.ipynb --output executed.ipynb --output-dir outputs --ExecutePreprocessor.timeout=-1
python verify_results.py
```

Default input and output locations are `data/` and `outputs/`. You can override them via the notebook configuration or the environment variables `BACI_DATA_DIR` and `SLACK_OUTPUT_DIR`. If using a custom output directory, pass it to the verification script, e.g. `python verify_results.py --output-dir /path/to/outputs`.

### Reuse existing annual network caches

The notebook automatically reuses the version-specific annual network cache if available. To reuse caches made with the earlier equivalent aggregation procedure, set `BACI_CACHE_DIR` to the directory containing `edges_2017.csv.gz`, ..., `edges_2024.csv.gz`. Each file must contain `source`, `sector`, `hs6`, `weight`, `q`, and `v_q` and must have been generated from HS17 V202601 using the same sector mapping. The official country-code CSV is still required. If uncertain about cache provenance, rebuild from the raw CSVs by setting `REBUILD_CACHE = True`.

Processing the original bilateral files requires substantial disk space and may take longer than using existing caches.

## 4. Outputs

The generated files are saved under the output directory:

```text
outputs/
├── paper_figures/   # PDF and 350-DPI PNG
├── paper_tables/    # CSV and LaTeX tabular fragments
├── paper_results/   # Detailed numerical results
├── cache/          # Annual networks, unless overridden
├── A_observed_by_year.csv
├── A_source_dominance.csv.gz
├── D_value_vs_quantity.csv
└── ORF_revised_figures_and_tables.zip
```

The five empirical figures cover temporal trends, the pivotality heatmap, Shapley contributions, matched value-versus-quantity paths, and Slack versus HHI. File identifiers are independent of manuscript numbering (which includes a toy illustration).

The five empirical table files cover quota sensitivity, concentration correlations, exporter cases, sector-level decomposition, and sensitivity to trade-value cutoffs and exclusion of 2024. The LaTeX files contain `tabular` fragments for use with `booktabs`; add the manuscript captions and labels around them.

## 5. Reproducibility checks

The notebook checks that all annual networks have unique positive exporter–product links, that source codes have country labels, and that baseline measures agree across the two calculation paths. For each of the 504 Shapley records, the three signed contributions must sum to the observed change (absolute tolerance 1e-10).

The reference outputs were regenerated from the eight existing BACI HS17 V202601 annual caches. All 12 supporting result CSVs match the previously generated numerical results within floating-point tolerance. The raw aggregation and cache reload were also tested on a small synthetic dataset. The full raw BACI download and aggregation, and Google Drive mounting, were not retested in the validation environment.

The expected reference-quota reweighting shares are 93.5% for minimum Slack, 74.6% for fifth-percentile Slack, 78.9% for the pivotal-source fraction and 15.2% for the pivotal-edge fraction. These are shares of summed absolute Shapley contributions, not causal effects or shares of the net change. The exporter case table reports Slack to three decimal places to avoid double rounding.

Run `python verify_results.py` after completing the notebook to compare all 12 reference numerical CSVs and the five table CSVs. The script also checks that the expected figure files exist; it does not compare PDF bytes or rendered image pixels.

## Citation

Please cite the accompanying manuscript, *Temporal Dynamics of Slack-Based Fragility in International Trade Networks: Link Turnover versus Weight Reallocation*, by Brian Daniel Bernhardt and Mario Rosario Guarracino, along with the BACI data source. No publication DOI is assigned here. Update the citation metadata when the manuscript's final publication details are available.
