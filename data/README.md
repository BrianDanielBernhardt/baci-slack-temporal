# Data acquisition

Obtain the CEPII BACI **HS17 V202601** archive from the [official BACI database](https://www.cepii.fr/cepii/en/bdd_modele/bdd_modele_item.asp?id=37). Use the same release as the manuscript. Extract it locally. Place these files in this directory (or specify another directory using `BACI_DATA_DIR`):

```text
BACI_HS17_Y2017_V202601.csv
BACI_HS17_Y2018_V202601.csv
BACI_HS17_Y2019_V202601.csv
BACI_HS17_Y2020_V202601.csv
BACI_HS17_Y2021_V202601.csv
BACI_HS17_Y2022_V202601.csv
BACI_HS17_Y2023_V202601.csv
BACI_HS17_Y2024_V202601.csv
country_codes_V202601.csv
```

Annual files must include `i` (exporter code), `k` (HS6 product), `v` (thousands of USD), and `q` (quantity). The country codebook must include `country_code` and `country_name`. The original bilateral importer field is not needed because the analysis aggregates across importers.

Raw files and intermediate caches are excluded from version control. Do not commit the downloaded archives. If using the caches from a prior compatible run, configure `BACI_CACHE_DIR` as described in the main README.

Source: CEPII, BACI, HS17, V202601. See the official database documentation and terms of use.
