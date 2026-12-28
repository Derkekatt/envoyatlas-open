package bridge

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/zond/godip"
)

func blockedFixture(t *testing.T) (MapDefinition, SetupDefinition) {
	t.Helper()
	var board MapDefinition
	var setup SetupDefinition
	if err := json.Unmarshal(fixture(t, "small", "map.json"), &board); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(fixture(t, "small", "setup.json"), &setup); err != nil {
		t.Fatal(err)
	}
	board.Regions = append(board.Regions, Region{ID: "mountain", Name: "Fjell", Terrain: "blocked"})
	return board, setup
}

func blockedJSON(t *testing.T, value any) []byte {
	t.Helper()
	result, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	return result
}

func TestBlockedNodeHasNoMovementFlagsOrPaths(t *testing.T) {
	board, setup := blockedFixture(t)
	judge, err := LoadMap(blockedJSON(t, board), blockedJSON(t, setup), nil)
	if err != nil {
		t.Fatal(err)
	}
	if !judge.Graph().Has("mountain") || len(judge.Graph().Flags("mountain")) != 0 || len(judge.Graph().Edges("mountain", false)) != 0 || judge.Graph().SC("mountain") != nil {
		t.Fatal("blocked must be an inert, non-SC map node")
	}
	for _, test := range []struct{ from, to, kind string }{{"a", "b", "Army"}, {"north_sea", "port/north", "Fleet"}} {
		position := Position{Phase: Phase{1901, "Spring", "Movement"}, Units: map[string]Unit{test.from: {"Red", test.kind}}}
		result, err := Resolve(blockedJSON(t, board), blockedJSON(t, setup), Request{Position: &position, Orders: []Order{{Kind: "move", From: test.from, To: test.to}}})
		if err != nil || result.Units[test.to].Nation != "Red" {
			t.Fatalf("ordinary %s move must remain legal: %+v %v", test.kind, result, err)
		}
	}
}

func TestBlockedMoveBuildRetreatAndSupportAreRejected(t *testing.T) {
	board, setup := blockedFixture(t)
	for _, test := range []struct {
		phase, source, unit string
		order               Order
	}{
		{"Movement", "a", "Army", Order{Kind: "move", From: "a", To: "mountain"}},
		{"Movement", "north_sea", "Fleet", Order{Kind: "move", From: "north_sea", To: "mountain"}},
		{"Movement", "a", "Army", Order{Kind: "support_hold", From: "a", Target: "mountain"}},
		{"Movement", "a", "Army", Order{Kind: "support_move", From: "a", SupportedFrom: "b", To: "mountain"}},
		{"Movement", "north_sea", "Fleet", Order{Kind: "convoy", From: "north_sea", SupportedFrom: "a", To: "mountain"}},
		{"Adjustment", "", "", Order{Kind: "build", From: "mountain", UnitType: "Army"}},
		{"Retreat", "a", "Army", Order{Kind: "retreat", From: "a", To: "mountain"}},
	} {
		t.Run(test.order.Kind+test.unit, func(t *testing.T) {
			position := Position{Phase: Phase{1901, "Spring", test.phase}, Units: map[string]Unit{}, SupplyCenters: map[string]string{"a": "Red", "c": "Blue"}}
			if test.phase == "Adjustment" {
				position.Phase.Season = "Fall"
			}
			if test.source != "" {
				unit := Unit{"Red", test.unit}
				if test.phase == "Retreat" {
					position.Dislodged = map[string]Unit{test.source: unit}
				} else {
					position.Units[test.source] = unit
				}
			}
			checked, err := Validate(blockedJSON(t, board), blockedJSON(t, setup), Request{Position: &position, Orders: []Order{test.order}})
			if err != nil || !strings.Contains(checked.Validations[test.order.From], "blokkert") {
				t.Fatalf("expected explicit blocked validation: %+v %v", checked, err)
			}
			resolved, err := Resolve(blockedJSON(t, board), blockedJSON(t, setup), Request{Position: &position, Orders: []Order{test.order}})
			if err != nil {
				t.Fatal(err)
			}
			if _, exists := resolved.Units["mountain"]; exists {
				t.Fatal("order created a unit in a blocked region")
			}
		})
	}
}

func TestBlockedMapAndPositionAssignmentsCannotBypassGuard(t *testing.T) {
	for _, role := range []string{"SC", "coast", "army_edge", "fleet_edge", "setup_unit", "home", "center", "position_unit", "position_dislodged", "position_center", "dislodger", "bounce"} {
		t.Run(role, func(t *testing.T) {
			board, setup := blockedFixture(t)
			var position *Position
			switch role {
			case "SC":
				board.Regions[len(board.Regions)-1].SupplyCenter = true
			case "coast":
				board.Regions[len(board.Regions)-1].Coasts = []string{"north"}
			case "army_edge":
				board.Connections = append(board.Connections, Connection{"a", "mountain", []string{"army"}})
			case "fleet_edge":
				board.Connections = append(board.Connections, Connection{"north_sea", "mountain", []string{"fleet"}})
			case "setup_unit":
				setup.Units = append(setup.Units, StartingUnit{"mountain", "Red", "Army"})
			case "home":
				setup.Homes["Red"] = append(setup.Homes["Red"], "mountain")
			case "center":
				setup.SupplyCenters = map[string]string{"mountain": "Red"}
			default:
				position = &Position{Phase: Phase{1901, "Spring", "Movement"}, Units: map[string]Unit{}, SupplyCenters: map[string]string{}}
				switch role {
				case "position_unit":
					position.Units["mountain"] = Unit{"Red", "Army"}
				case "position_dislodged":
					position.Dislodged = map[string]Unit{"mountain": {"Red", "Fleet"}}
				case "position_center":
					position.SupplyCenters["mountain"] = "Red"
				case "dislodger":
					position.Dislodgers = map[string]string{"a": "mountain"}
				case "bounce":
					position.Bounces = map[string]map[string]bool{"mountain": {"a": true}}
				}
			}
			if _, err := LoadMap(blockedJSON(t, board), blockedJSON(t, setup), position); err == nil {
				t.Fatal("accepted invalid blocked assignment")
			}
		})
	}
}

func TestDuplicateStartingOrCurrentCoastUnitsAreNeverOverwritten(t *testing.T) {
	for _, locations := range [][]string{{"a", "a"}, {"port/north", "port/south"}} {
		board, setup := blockedFixture(t)
		unitType := string(godip.Army)
		if locations[0] != "a" {
			unitType = string(godip.Fleet)
		}
		setup.Units = []StartingUnit{{locations[0], "Red", unitType}, {locations[1], "Blue", unitType}}
		if _, err := LoadMap(blockedJSON(t, board), blockedJSON(t, setup), nil); err == nil || !strings.Contains(err.Error(), "flere startenheter") {
			t.Fatalf("duplicate starting unit accepted: %v", err)
		}
		if locations[0] != locations[1] {
			setup.Units = nil
			position := &Position{Phase: Phase{1901, "Spring", "Movement"}, Units: map[string]Unit{locations[0]: {"Red", unitType}, locations[1]: {"Blue", unitType}}}
			if _, err := LoadMap(blockedJSON(t, board), blockedJSON(t, setup), position); err == nil {
				t.Fatal("two simultaneous units in named coasts accepted")
			}
		}
	}
}
