"""Tests for R-32 engineering → ProductGraph typed specs allowlist."""

from __future__ import annotations

from app.services.r32_graph_specs import (
    extract_r32_specs,
    extract_r32_specs_from_product,
    split_gap_fill_and_always,
)


COOLING_ROW = {
    "SKU": "GLXS5BA4210",
    "brand": "Goodman",
    "productFamily": "GLXS5",
    "seriesName": "GLXS5B",
    "releaseStatus": "Active",
    "productCategory": "Unitary",
    "productClassPim": "Split Air Conditioner",
    "functionCategory": "Cooling Only",
    "unitType": "Outdoor",
    "systemFamily": "Unitary Split System",
    "marketType": "Residential-Single Family",
    "tonnage": 3.5,
    "afue": None,
    "seer2Hsvtc": None,
    "modelEfficiency": "15.2 SEER2",
    "eer2Hsvtc": None,
    "hspf2Hsvtc": None,
    "coolingCapacityRated": None,
    "heatingCapacityRated": None,
    "highfireInputCapacity": None,
    "highfireOutputCapacity": None,
    "refrigerantType": "R-32",
    "powerVoltage": "208/230 V",
    "powerPhase": "1 Ph",
    "powerFrequency": "60 Hz",
    "minCircuitAmps": "19.3 A",
    "maxOvercurrentProtection": "30 A",
    "compressorStages": "Single Stage",
    "compressorType": "Scroll",
    "motorSpeedType": None,
    "dimensionsUnitWidth": "35.5 in",
    "dimensionsUnitHeight": "36.5 in",
    "dimensionsUnitDepth": "35.5 in",
    "installationType": None,
    "installationConfiguration": None,
    "communicationFeatureType": "Non-Communicating",
    "shortDescription": "Goodman Split Air Conditioner 15.2 SEER2, Single Stage",
    "soundPressureHighCooling": "73.8 dBA",
    "weightUnit": None,
    "factoryStdRefrigerantCharge": "141 oz",
    "standardLineSetLengthMax": "79 ft",
    "standardLineSetLengthVertical": "50 ft",
    "valveSizeLiquidOd": "3/8 in",
    "valveSizeSuctionOd": "7/8 in",
    "expansionDevice": None,
    "heatExchangerType": None,
    "noxBurnerType": None,
    "casedVsUncased": None,
    "registeredPartsWarrantyResidential": "ALL PARTS - 10 YEARS PARTS",
    "standardPartsWarrantyResidential": "ALL PARTS - 5 YEARS PARTS",
    "registeredUnitReplacementWarrantyResidential": "10 YEARS UNIT REPLACEMENT",
    "standardUnitReplacementWarrantyResidential": "5 YEARS UNIT REPLACEMENT",
    "registeredPartsWarrantyCommercial": "ALL PARTS - 5 YEARS PARTS",
    "standardPartsWarrantyCommercial": "ALL PARTS - 5 YEARS PARTS",
    "registeredPartsWarrantyMultifamily": "ALL PARTS - 10 YEARS PARTS",
    "standardPartsWarrantyMultifamily": "ALL PARTS - 5 YEARS PARTS",
    "truckFactor": "0.0000",
    "usHtsCode": "8415.90.8065",
    "componentsProductReference": "ABK-20;ASC01A",
}


FURNACE_ROW = {
    "SKU": "GR9S800603AN",
    "brand": "Goodman",
    "functionCategory": "Heating Only",
    "unitType": "Indoor",
    "productClassPim": "Gas Furnace",
    "afue": "80 %",
    "highfireInputCapacity": "60000 Btu/H",
    "highfireOutputCapacity": "48000 Btu/H",
    "refrigerantType": "R-32",
    "motorSpeedType": "Nine Speed ECM",
    "powerVoltage": "115 V",
    "compressorStages": None,
    "installationConfiguration": "Upflow/Horizontal",
    "minCircuitAmps": "8.7 A",
    "maxOvercurrentProtection": "15 A",
    "dimensionsUnitWidth": "14 in",
    "shortDescription": "Goodman 80% AFUE Gas Furnace",
    "noxBurnerType": "Low NOx",
    "numberOfBurners": "3",
    "numberOfSpeeds": None,
}


AIR_HANDLER_ROW = {
    "SKU": "AWST24SU1305",
    "brand": "Goodman",
    "functionCategory": "Air Handler",
    "productClassPim": "Air Handler",
    "numberOfSpeeds": "5",
    "noxBurnerType": None,
    "numberOfBurners": None,
}


def test_extract_cooling_outdoor_derives_btu_and_seer_from_efficiency():
    specs = extract_r32_specs(COOLING_ROW)

    assert specs["sku"] == "GLXS5BA4210"
    assert specs["model"] == "GLXS5BA4210"
    assert specs["tonnage"] == 3.5
    assert specs["btu"] == 42000
    assert specs["seer"] == 15.2
    assert specs["refrigerant"] == "r32"
    assert specs["voltage"] == 208
    assert specs["stages"] == "Single Stage"
    assert specs["unit_type"] == "Outdoor"
    assert specs["function_category"] == "Cooling Only"
    assert specs["width"] == "35.5 in"
    assert specs["warranty_parts"] == "ALL PARTS - 10 YEARS PARTS"
    assert specs["warranty_parts_standard"] == "ALL PARTS - 5 YEARS PARTS"
    assert specs["warranty_unit"] == "10 YEARS UNIT REPLACEMENT"
    assert specs["warranty_unit_standard"] == "5 YEARS UNIT REPLACEMENT"
    assert specs["warranty_parts_commercial"] == "ALL PARTS - 5 YEARS PARTS"
    assert specs["warranty_parts_multifamily"] == "ALL PARTS - 10 YEARS PARTS"
    assert specs["source_r32"] is True
    assert "truckFactor" not in specs
    assert "usHtsCode" not in specs
    assert "componentsProductReference" not in specs


def test_extract_furnace_drops_spurious_refrigerant_and_uses_input_btu():
    specs = extract_r32_specs(FURNACE_ROW)

    assert specs["afue"] == 80
    assert specs["btu"] == 60000
    assert specs["furnace_input_btu"] == 60000
    assert specs["furnace_output_btu"] == 48000
    assert specs["motor_type"] == "Nine Speed ECM"
    assert specs["airflow"] == "Upflow/Horizontal"
    assert specs["nox_burner"] == "Low NOx"
    assert specs["number_of_burners"] == 3
    assert "number_of_speeds" not in specs
    assert "refrigerant" not in specs


def test_extract_air_handler_number_of_speeds():
    specs = extract_r32_specs(AIR_HANDLER_ROW)
    assert specs["number_of_speeds"] == 5
    assert "nox_burner" not in specs
    assert "number_of_burners" not in specs


def test_split_gap_fill_keeps_shopify_overlap_separate():
    specs = extract_r32_specs(COOLING_ROW)
    gap, always = split_gap_fill_and_always(specs)

    assert gap["btu"] == 42000
    assert gap["seer"] == 15.2
    assert gap["refrigerant"] == "r32"
    assert "tonnage" in always
    assert "unit_type" in always
    assert always["source_r32"] is True
    assert "btu" not in always


def test_extract_from_raw_json_roundtrip():
    import json

    specs = extract_r32_specs_from_product(
        sku="GLXS5BA4210",
        raw_json=json.dumps(COOLING_ROW),
    )
    assert specs["sku"] == "GLXS5BA4210"
    assert specs["btu"] == 42000
