"""Compare regenerated numerical results with the reference replication outputs."""
from argparse import ArgumentParser
from pathlib import Path
import pandas as pd


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=Path('outputs'))
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / 'reference_outputs'
    out = args.output_dir
    checked = 0
    for folder in ('results', 'tables'):
        for ref in sorted((root / folder).glob('*.csv')):
            if folder == 'tables':
                actual = out / 'paper_tables' / ref.name
            else:
                actual = out / 'paper_results' / ref.name
                if not actual.exists():
                    actual = out / ref.name
            if not actual.is_file():
                raise FileNotFoundError(actual)
            pd.testing.assert_frame_equal(
                pd.read_csv(actual), pd.read_csv(ref),
                check_dtype=False, rtol=1e-10, atol=1e-12,
            )
            checked += 1
            print(f'PASS {folder}/{ref.name}')
    for ref in sorted((root / 'figures').glob('*')):
        actual = out / 'paper_figures' / ref.name
        if not actual.is_file() or actual.stat().st_size == 0:
            raise FileNotFoundError(actual)
    print(f'All {checked} numerical CSVs match; all expected figures exist.')


if __name__ == '__main__':
    main()
