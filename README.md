# Temporal Dynamics of Slack-Based Fragility in International Trade Networks

**Link Turnover versus Weight Reallocation**

Replication code accompanying the research manuscript by Brian Daniel Bernhardt and Mario Rosario Guarracino.

This repository constructs annual weighted exporter–product networks from CEPII BACI HS17 (2017–2024, release V202601). It studies quota-based Slack and pivotality, separates the intensive and extensive margins using a Shapley decomposition, and compares Slack with conventional concentration measures. It also examines sensitivity to quotas, minimum trade values, the last observation year, the use of physical quantities and fixed reference unit values, extreme exporters, and conditional weight randomization.

## Interactive research atlas

Explore the empirical results through interactive charts, geographic maps, selected exporter–product networks, and robustness comparisons.

**[Download the interactive Slack Trade Atlas](https://raw.githubusercontent.com/BrianDanielBernhardt/baci-slack-temporal/main/slack_trade_atlas_editorial.html)**

Save the HTML file and open it in a modern web browser. The atlas is self-contained and works offline. See Section 7 for regeneration instructions.

## Repository contents

| Path | Description |
|---|---|
| `reproduce.ipynb` | Complete analysis in execution order, suitable for Google Colab or local Jupyter |
| `requirements.txt` | Versions of the main analysis and notebook dependencies used for the validation |
| `data/README.md` | BACI acquisition instructions and expected input layout |
| `reference_outputs/figures/` | Five empirical figures, in PDF and PNG |
| `reference_outputs/tables/` | Five empirical tables in CSV and LaTeX tabular format |
| `reference_outputs/results/` | Reference numerical results, including the 504 Shapley contributions and 144 baseline/cutoff observations |
| `verify_results.py` | Compares newly generated baseline result CSVs and tables against the reference outputs |
| `slack_robustness/` | Three additional robustness scripts, shared implementation, tests, and an optional Jupyter runner |
| `reference_outputs/robustness/` | Numerical results and supplementary PDF/PNG figures for the additional analyses |
| `slack_trade_atlas_editorial.html` | Standalone interactive atlas of baseline and robustness results |
| `build_slack_atlas_editorial.py` | Reusable Python generator for the interactive atlas |
| `CITATION.cff` | Citation metadata for the replication code |

The original data, annual caches and generated working files are intentionally excluded. The illustrative TikZ network and toy-example table in the manuscript are typeset in LaTeX and are not among the five empirical figures and tables generated here. The interactive atlas includes supplementary geographic and network visualizations based on the deposited numerical results.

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

The five original empirical table files cover quota sensitivity, concentration correlations, exporter cases, sector-level decomposition, and sensitivity to trade-value cutoffs and exclusion of 2024. The LaTeX files contain `tabular` fragments for use with `booktabs`; add the manuscript captions and labels around them. The revised manuscript supplements the original sensitivity table with matched-sample and fixed-unit-value results from `reference_outputs/robustness/01_constant_unit_values/contribution_shares.csv`, and includes a randomized benchmark table derived from `reference_outputs/robustness/03_shapley_sensitivity/null_summary.csv`.

## 5. Reproducibility checks

The notebook checks that all annual networks have unique positive exporter–product links, that source codes have country labels, and that baseline measures agree across the two calculation paths. For each of the 504 Shapley records, the three signed contributions must sum to the observed change (absolute tolerance 1e-10).

The reference outputs were regenerated from the eight existing BACI HS17 V202601 annual caches. All 12 supporting result CSVs match the previously generated numerical results within floating-point tolerance. The raw aggregation and cache reload were also tested on a small synthetic dataset. The full raw BACI download and aggregation, and Google Drive mounting, were not retested in the validation environment.

The expected reference-quota reweighting shares are 93.5% for minimum Slack, 74.6% for fifth-percentile Slack, 78.9% for the pivotal-source fraction and 15.2% for the pivotal-edge fraction. These are shares of summed absolute Shapley contributions, not causal effects or shares of the net change. The exporter case table reports Slack to three decimal places to avoid double rounding.

Run `python verify_results.py` after completing the notebook to compare all 12 reference numerical CSVs and the five table CSVs. The script also checks that the expected figure files exist; it does not compare PDF bytes or rendered image pixels.

## 6. Additional robustness analyses

The extension uses the same HS17 V202601 annual data, six sector definitions, reference quota (0.7), and exporter–product aggregation as the baseline notebook.

After installing the requirements, run the three analyses locally from the repository root:

```bash
python -m pip install -r slack_robustness/requirements.txt
python slack_robustness/test_engine.py
python slack_robustness/run_all.py --reps 499
```

By default, the extension reuses `outputs/cache/HS17_V202601/edges_2017.csv.gz` through `edges_2024.csv.gz`, or rebuilds missing annual caches from the raw CSVs in `data/`. Non-default locations can be supplied with `--cache-dir` and `--data-dir`. For a pilot, use `--reps 19 --out outputs/robustness_pilot`; do not use the pilot as a publication-level randomization run. See [the robustness README](slack_robustness/README.md) for all options and the exact definitions. The same scripts can also be run through `slack_robustness/Run_Robustness.ipynb`.

Results are generated under `outputs/robustness/` and archived as `outputs/slack_robustness_results.zip`. The deposited reference outputs are organized as follows:

| Directory | Analysis |
|---|---|
| `reference_outputs/robustness/01_constant_unit_values/` | Quantity-matched nominal weights and fixed product reference unit values (2017–2019); contribution shares and coverage |
| `reference_outputs/robustness/02_extreme_exporters/` | Minimum-exporter identity and persistence, bottom-3/bottom-5 Slack, exclusions from rankings, and common-link 2023–2024 comparison |
| `reference_outputs/robustness/03_shapley_sensitivity/` | Leave-one-sector/year-out sensitivity; 499 conditional within-product weight-growth permutations (seed 20261221) |

The extension reproduces the four baseline reweighting shares. Under quantity matching, the minimum-Slack reweighting share is 76.7%; using fixed reference unit values on the same matched support gives 74.0%. The corresponding share after excluding Guinea and Chile from their respective candidate rankings is 92.5%. Across the leave-one-sector-out and leave-one-transition-out checks it remains above 91%.

The conditional randomization benchmark preserves observed endpoint topologies, initial and entry weights, exiting links, and persistent product trade totals. It yields higher reweighting shares than the observed decomposition; for minimum Slack the randomized mean is 98.99%, versus 93.48% observed. The reference distribution is not a sampling confidence interval and does not establish predictive validity or causality. Unit values are proxies rather than exact prices.

Each robustness directory contains a `baseline_validation.csv` file. Check that the four original manuscript shares match before interpreting the new outputs. The original `verify_results.py` validates the baseline notebook only; it is not an all-files validator for these additional analyses. Full signed contributions and supplementary figures are provided for transparency.

## 7. Interactive visualization and research atlas

The atlas complements the manuscript and replication package with interactive exploration of:

- Annual Slack and pivotality trends, quota sensitivity, and sector comparisons.
- Geographic exporter rankings, minimum-exporter persistence, and selected exporter–product connections.
- Signed and absolute Shapley contributions and trade-value threshold sensitivity.
- Quantity-matched and fixed-unit-value comparisons, extreme-exporter exclusions, bottom-three and bottom-five Slack, and leave-one-out checks.
- Conditional weight-randomization distributions and reference intervals.
- Concentration measures, exporter materiality, and searchable, downloadable result tables.

### Open the atlas

Download [slack_trade_atlas_editorial.html](slack_trade_atlas_editorial.html) and open it locally in a web browser. No installation, internet connection, or raw BACI files are required.

### Regenerate the atlas

From the repository root, run:

```bash
python build_slack_atlas_editorial.py --output slack_trade_atlas_editorial.html
```

By default, the generator reads the deposited reference outputs. To use newly generated baseline and robustness results instead, run:

```bash
python build_slack_atlas_editorial.py --fresh --output slack_trade_atlas_editorial.html
```

The generator uses the Python standard library and requires no additional packages. The fresh mode reads `outputs/paper_results/` and `outputs/robustness/`. Custom result directories can be supplied using `--results-dir` and `--robustness-dir`.

The geographic and network views represent selected exporters and their main product connections available in the deposited results, not the complete underlying BACI networks. The atlas visualizes existing empirical outputs and does not introduce additional estimations. Randomization reference intervals are not sampling confidence intervals.

## Citation

Please cite the accompanying manuscript, *Temporal Dynamics of Slack-Based Fragility in International Trade Networks: Link Turnover versus Weight Reallocation*, by Brian Daniel Bernhardt and Mario Rosario Guarracino, along with the BACI data source. No publication DOI is assigned here. Update the citation metadata when the manuscript's final publication details are available.
