package bridge

import (
	"encoding/json"
	"testing"
)

func coringBuildFixture(t *testing.T) ([]byte, []byte, Position) {
	t.Helper()
	board := MapDefinition{SchemaVersion: 1, ID: "core-build", Version: 1,
		Regions: []Region{{ID: "red_home", Terrain: "land", SupplyCenter: true},
			{ID: "blue_home", Terrain: "land", SupplyCenter: true},
			{ID: "port", Terrain: "coast", SupplyCenter: true, Coasts: []string{"north", "south"}},
			{ID: "sea", Terrain: "sea"}, {ID: "plain", Terrain: "land"}, {ID: "blocked", Terrain: "blocked"}},
		Connections: []Connection{{From: "port/north", To: "sea", Modes: []string{"fleet"}},
			{From: "red_home", To: "blue_home", Modes: []string{"army"}}}}
	setup := SetupDefinition{ID: "core-setup", MapID: board.ID, MapVersion: 1, Nations: []string{"Red", "Blue"},
		Homes: map[string][]string{"Red": {"red_home"}, "Blue": {"blue_home"}}}
	mapJSON, _ := json.Marshal(board)
	setupJSON, _ := json.Marshal(setup)
	position := Position{Phase: Phase{Year: 1901, Season: "Fall", Type: "Adjustment"}, Units: map[string]Unit{},
		SupplyCenters: map[string]string{"red_home": "Red", "blue_home": "Blue", "port": "Red"}}
	return mapJSON, setupJSON, position
}

func TestCoredBuildKeepsOriginalHomesAndRequiresEarnedRightForOwner(t *testing.T) {
	board, setup, position := coringBuildFixture(t)
	position.SupplyCenters["blue_home"] = "Red"
	request := Request{Position: &position, Orders: []Order{{Kind: "build", From: "blue_home", UnitType: "Army"}}}
	checked, err := Validate(board, setup, request)
	if err != nil || checked.Validations["blue_home"] == "OK" {
		t.Fatalf("foreign original home unexpectedly buildable: %+v %v", checked, err)
	}
	request.CoredHomes = map[string][]string{"Red": {"blue_home"}, "Blue": {"blue_home"}}
	checked, err = Validate(board, setup, request)
	if err != nil || checked.Validations["blue_home"] != "OK" {
		t.Fatalf("completed core should be buildable: %+v %v", checked, err)
	}
	result, err := Resolve(board, setup, request)
	if err != nil || result.Units["blue_home"] != (Unit{Nation: "Red", Type: "Army"}) {
		t.Fatalf("cored build failed: %+v %v", result, err)
	}
	judge, err := LoadMap(board, setup, &position)
	if err != nil || string(*judge.Graph().SC("blue_home")) != "Blue" {
		t.Fatal("original graph homes changed", err)
	}
	position.SupplyCenters["blue_home"] = "Blue"
	request.CoredHomes = map[string][]string{"Red": {"blue_home"}}
	checked, err = Validate(board, setup, request)
	if err != nil || checked.Validations["blue_home"] != "OK" {
		t.Fatalf("original home owner lost build right: %+v %v", checked, err)
	}
	request.Orders[0].From = "port/north"
	request.Orders[0].UnitType = "Fleet"
	request.CoredHomes = map[string][]string{"Blue": {"port"}}
	checked, err = Validate(board, setup, request)
	if err != nil || checked.Validations["port/north"] == "OK" {
		t.Fatalf("another nation's core leaked a right: %+v %v", checked, err)
	}
}

func TestCoredBuildKeepsTerrainCoastOccupancyAndSurplusRules(t *testing.T) {
	board, setup, base := coringBuildFixture(t)
	for _, tc := range []struct {
		name, source, unitType string
		units                  map[string]Unit
		want                   bool
	}{
		{"army on base", "port", "Army", map[string]Unit{}, true},
		{"fleet on named coast", "port/north", "Fleet", map[string]Unit{}, true},
		{"fleet missing named coast", "port", "Fleet", map[string]Unit{}, false},
		{"army on coast part", "port/north", "Army", map[string]Unit{}, false},
		{"fleet in land", "red_home", "Fleet", map[string]Unit{}, false},
		{"occupied other coast", "port/north", "Fleet", map[string]Unit{"port/south": {Nation: "Red", Type: "Fleet"}}, false},
		{"no surplus", "port/north", "Fleet", map[string]Unit{"red_home": {Nation: "Red", Type: "Army"}, "sea": {Nation: "Red", Type: "Fleet"}}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			position := base
			position.Units = tc.units
			checked, err := Validate(board, setup, Request{Position: &position, CoredHomes: map[string][]string{"Red": {"port"}},
				Orders: []Order{{Kind: "build", From: tc.source, UnitType: tc.unitType}}})
			if err != nil || (checked.Validations[tc.source] == "OK") != tc.want {
				t.Fatalf("unexpected cored validation: %+v %v", checked, err)
			}
		})
	}
}

func TestCoredHomesRejectMalformedRightsAndDoubleBuilds(t *testing.T) {
	board, setup, position := coringBuildFixture(t)
	for _, homes := range []map[string][]string{{"Unknown": {"port"}}, {"Red": {"port/north"}}, {"Red": {"sea"}},
		{"Red": {"plain"}}, {"Red": {"blocked"}}, {"Red": {"missing"}}, {"Red": {"port", "port"}}} {
		for _, resolve := range []bool{false, true} {
			var err error
			if resolve {
				_, err = Resolve(board, setup, Request{Position: &position, CoredHomes: homes})
			} else {
				_, err = Validate(board, setup, Request{Position: &position, CoredHomes: homes})
			}
			if err == nil {
				t.Fatalf("malformed rights accepted: %+v", homes)
			}
		}
	}
	result, err := Resolve(board, setup, Request{Position: &position, CoredHomes: map[string][]string{"Red": {"port"}},
		Orders: []Order{{Kind: "build", From: "port/north", UnitType: "Fleet"}, {Kind: "build", From: "port/south", UnitType: "Fleet"}}})
	if err == nil {
		if len(result.Units) > 1 {
			t.Fatal("double build through separate coasts", result)
		}
	}
}
