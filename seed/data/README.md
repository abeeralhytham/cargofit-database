# CARGOFIT – Data Generation (SIMULATED DATA)

These scripts produce the simulated datasets listed as P-02 and M-01 in
`CARGOFIT_Data_Classification.xlsx`. Every row they write is tagged
`data_type = SIMULATED`. They use a fixed random seed (42), so the same
command always produces the same data.

Requirements: Python 3 (standard library only).

## 1. Packing scenarios (P-02)

```
python generate_packing_scenarios.py --instances 20 --out packing_synthetic_simulated.csv
```

To add weights and stacking attributes to the real Bischoff & Ratcliff
instances (thpack1–thpack7 from OR-Library), pass the downloaded file:

```
python generate_packing_scenarios.py --thpack thpack1.txt --out packing_br_augmented.csv
```

## 2. Shipments and carriers (M-01)

```
python generate_shipments_carriers.py --shipments 500 --carriers 60
```

This writes `shipments_simulated.csv` and `carriers_simulated.csv`.

## Assumptions

All value ranges are set in the `CONFIG` block at the top of each script,
for example parcel density 60–350 kg/m³, a 70 kg single-parcel limit,
vehicle capacities and price per kg. These are assumptions: state and
justify them in the report, and change them if your supervisor suggests
different values.
