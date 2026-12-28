package bridge

import (
	"encoding/json"
	"testing"
)

func convoyFixture(t *testing.T) ([]byte, []byte, Position) {
	t.Helper()
	board := MapDefinition{SchemaVersion: 1, ID: "convoy-map", Version: 1,
		Regions:     []Region{{ID: "a", Terrain: "coast", SupplyCenter: true}, {ID: "c", Terrain: "coast", SupplyCenter: true}, {ID: "s", Terrain: "sea"}, {ID: "t", Terrain: "sea"}, {ID: "u", Terrain: "sea"}},
		Connections: []Connection{{From: "a", To: "s", Modes: []string{"fleet"}}, {From: "c", To: "s", Modes: []string{"fleet"}}, {From: "s", To: "t", Modes: []string{"fleet"}}, {From: "s", To: "u", Modes: []string{"fleet"}}}}
	setup := SetupDefinition{ID: "convoy-setup", MapID: board.ID, MapVersion: 1, Nations: []string{"Red", "Blue"}, Homes: map[string][]string{"Red": {"a"}, "Blue": {"c"}}}
	raw, _ := json.Marshal(board)
	seed, _ := json.Marshal(setup)
	pos := Position{Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"}, Units: map[string]Unit{"a": {Nation: "Red", Type: "Army"}, "s": {Nation: "Red", Type: "Fleet"}}}
	return raw, seed, pos
}

func TestConvoyUsesOrdersWithoutPermanentArmySeaEdges(t *testing.T) {
	board, setup, pos := convoyFixture(t)
	orders := []Order{{Kind: "move_via_convoy", From: "a", To: "c"}, {Kind: "convoy", From: "s", SupportedFrom: "a", To: "c"}}
	checked, err := Validate(board, setup, Request{Position: &pos, Orders: orders})
	if err != nil {
		t.Fatal(err)
	}
	if checked.Validations["a"] != "OK" || checked.Validations["s"] != "OK" || checked.Phase.Type != "Movement" {
		t.Fatalf("wrong validation: %+v", checked)
	}
	result, err := Resolve(board, setup, Request{Position: &pos, Orders: orders})
	if err != nil {
		t.Fatal(err)
	}
	if result.Units["c"].Type != "Army" {
		t.Fatalf("convoy failed: %+v", result)
	}
	missing, err := Resolve(board, setup, Request{Position: &pos, Orders: orders[:1]})
	if err != nil {
		t.Fatal(err)
	}
	if missing.Units["a"].Type != "Army" {
		t.Fatal("army crossed sea without convoy order")
	}
	pos.Units["t"] = Unit{Nation: "Blue", Type: "Fleet"}
	pos.Units["u"] = Unit{Nation: "Blue", Type: "Fleet"}
	orders = append(orders, Order{Kind: "move", From: "t", To: "s"}, Order{Kind: "support_move", From: "u", SupportedFrom: "t", To: "s"})
	disrupted, err := Resolve(board, setup, Request{Position: &pos, Orders: orders})
	if err != nil {
		t.Fatal(err)
	}
	if disrupted.Units["a"].Type != "Army" || disrupted.Dislodged["s"].Type != "Fleet" {
		t.Fatalf("convoy disruption failed: %+v", disrupted)
	}
}

func TestThirtyNationFullYearAndPositionReload(t *testing.T) {
	board, setup := fixture(t, "large", "map.json"), fixture(t, "large", "setup.json")
	result, err := Initialize(board, setup)
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 5; i++ {
		bytes, _ := json.Marshal(result.Position)
		var position Position
		if err := json.Unmarshal(bytes, &position); err != nil {
			t.Fatal(err)
		}
		var orders []Order
		if position.Phase.Type == "Movement" {
			for source := range position.Units {
				orders = append(orders, Order{Kind: "hold", From: source})
			}
		}
		result, err = Resolve(board, setup, Request{Position: &position, Orders: orders})
		if err != nil {
			t.Fatal(err)
		}
	}
	if result.Phase != (Phase{Year: 1902, Season: "Spring", Type: "Movement"}) || len(result.Units) != 30 {
		t.Fatalf("wrong full-year state: %+v", result)
	}
}
