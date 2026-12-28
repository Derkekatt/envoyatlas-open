package bridge

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/zond/godip"
)

func TestLoadsTwoMapsIncludingThirtyNations(t *testing.T) {
	smallMap := fixture(t, "small", "map.json")
	smallSetup := fixture(t, "small", "setup.json")
	small, err := LoadMap(smallMap, smallSetup, nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := len(small.Graph().Nations()); got != 2 {
		t.Fatalf("lite kart: fikk %d land, vil ha 2", got)
	}

	largeMap := fixture(t, "large", "map.json")
	largeSetup := fixture(t, "large", "setup.json")
	large, err := LoadMap(largeMap, largeSetup, nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := len(large.Graph().Nations()); got != 30 {
		t.Fatalf("stort kart: fikk %d land, vil ha 30", got)
	}
	if _, exists := large.Units()[godip.Province("r30")]; !exists {
		t.Fatal("startenheten for Nation30 mangler region-ID-en r30")
	}
}

func TestMoveReturnsOriginalRegionID(t *testing.T) {
	result := resolveSmall(t, Position{
		Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"},
		Units: map[string]Unit{"a": {Nation: "Red", Type: "Army"}},
	}, []Order{{Kind: "move", From: "a", To: "b"}})

	if got := result.Position.Units["b"]; got != (Unit{Nation: "Red", Type: "Army"}) {
		t.Fatalf("region-ID b ga feil enhet: %+v", got)
	}
	if result.Position.Phase.Type != string(godip.Retreat) {
		t.Fatalf("forventet retrettfase etter bevegelse, fikk %+v", result.Position.Phase)
	}
}

func TestSupportDislodgesAndRetreatReturnsThroughJSONState(t *testing.T) {
	movement := Position{
		Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"},
		Units: map[string]Unit{
			"a": {Nation: "Red", Type: "Army"},
			"d": {Nation: "Red", Type: "Army"},
			"b": {Nation: "Blue", Type: "Army"},
		},
	}
	result := resolveSmall(t, movement, []Order{
		{Kind: "move", From: "a", To: "b"},
		{Kind: "support_move", From: "d", SupportedFrom: "a", To: "b"},
	})
	if result.Position.Phase.Type != string(godip.Retreat) {
		t.Fatalf("forventet retrettfase, fikk %+v", result.Position.Phase)
	}
	if got := result.Position.Dislodged["b"]; got != (Unit{Nation: "Blue", Type: "Army"}) {
		t.Fatalf("forsvareren ved b ble ikke fordrevet: %+v", got)
	}

	retreated := resolveSmall(t, result.Position, []Order{{Kind: "retreat", From: "b", To: "e"}})
	if got := retreated.Position.Units["e"]; got != (Unit{Nation: "Blue", Type: "Army"}) {
		t.Fatalf("retretten beholdt ikke region-ID-en e: %+v", got)
	}
	if len(retreated.Position.Dislodged) != 0 {
		t.Fatalf("fordrevne enheter skulle være tomme etter retrett: %+v", retreated.Position.Dislodged)
	}
}

func TestEqualAttacksBounce(t *testing.T) {
	result := resolveSmall(t, Position{
		Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"},
		Units: map[string]Unit{
			"a": {Nation: "Red", Type: "Army"},
			"c": {Nation: "Blue", Type: "Army"},
		},
	}, []Order{
		{Kind: "move", From: "a", To: "b"},
		{Kind: "move", From: "c", To: "b"},
	})
	if _, exists := result.Position.Units["b"]; exists {
		t.Fatal("to like angrep skulle slåss uavgjort og ikke nå b")
	}
	if result.Position.Units["a"].Nation != "Red" || result.Position.Units["c"].Nation != "Blue" {
		t.Fatalf("enhetene ble ikke stående: %+v", result.Position.Units)
	}
	if !hasResolution(result.Resolutions, "ErrBounce") {
		t.Fatalf("forventet konfliktresultat ErrBounce, fikk %+v", result.Resolutions)
	}
}

func TestBuildAndDisband(t *testing.T) {
	built := resolveSmall(t, Position{
		Phase:         Phase{Year: 1901, Season: "Fall", Type: "Adjustment"},
		Units:         map[string]Unit{},
		SupplyCenters: map[string]string{"a": "Red", "b": "Neutral", "c": "Blue"},
	}, []Order{{Kind: "build", From: "a", UnitType: "Army"}})
	if got := built.Position.Units["a"]; got != (Unit{Nation: "Red", Type: "Army"}) {
		t.Fatalf("bygging ved a feilet: %+v", got)
	}

	disbanded := resolveSmall(t, Position{
		Phase:         Phase{Year: 1901, Season: "Fall", Type: "Adjustment"},
		Units:         map[string]Unit{"a": {Nation: "Red", Type: "Army"}, "d": {Nation: "Red", Type: "Army"}},
		SupplyCenters: map[string]string{"a": "Red", "b": "Neutral", "c": "Blue"},
	}, []Order{{Kind: "disband", From: "d"}})
	if _, exists := disbanded.Position.Units["d"]; exists {
		t.Fatalf("enheten ved d ble ikke fjernet: %+v", disbanded.Position.Units)
	}
	if _, exists := disbanded.Position.Units["a"]; !exists {
		t.Fatalf("enheten ved a skulle stå igjen: %+v", disbanded.Position.Units)
	}
}

func TestSeparateCoastsStaySeparate(t *testing.T) {
	judge, err := LoadMap(fixture(t, "small", "map.json"), fixture(t, "small", "setup.json"), nil)
	if err != nil {
		t.Fatal(err)
	}
	coasts := make(map[godip.Province]bool)
	for _, coast := range judge.Graph().Coasts("port") {
		coasts[coast] = true
	}
	if !coasts["port/north"] || !coasts["port/south"] {
		t.Fatalf("GoDip-grafen mangler en separat kyst: %+v", coasts)
	}
	edges := judge.Graph().Edges("port/north", false)
	if _, exists := edges["north_sea"]; !exists {
		t.Fatalf("nordkysten mangler forbindelsen til north_sea: %+v", edges)
	}
	if _, exists := edges["south_sea"]; exists {
		t.Fatalf("nordkysten fikk feilaktig sørforbindelsen: %+v", edges)
	}

	result := resolveSmall(t, Position{
		Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"},
		Units: map[string]Unit{"port/north": {Nation: "Red", Type: "Fleet"}},
	}, []Order{{Kind: "move", From: "port/north", To: "south_sea"}})
	if got := result.Position.Units["port/north"]; got.Nation != "Red" {
		t.Fatalf("ulovlig flåtebevegelse endret kyststedet: %+v", result.Position.Units)
	}
	if !hasResolution(result.Resolutions, "ErrIllegalMove") {
		t.Fatalf("forventet avvist flåtebevegelse, fikk %+v", result.Resolutions)
	}
}

func TestRejectsSetupForDifferentMapVersion(t *testing.T) {
	setup := strings.Replace(string(fixture(t, "small", "setup.json")), `"map_version": 1`, `"map_version": 2`, 1)
	if _, err := LoadMap(fixture(t, "small", "map.json"), []byte(setup), nil); err == nil {
		t.Fatal("oppsett for feil kartversjon skulle avvises")
	}
}

func TestUUIDMapAndDigitLeadingRegionIDsRemainUnchanged(t *testing.T) {
	var board MapDefinition
	var setup SetupDefinition
	if err := json.Unmarshal(fixture(t, "small", "map.json"), &board); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(fixture(t, "small", "setup.json"), &setup); err != nil {
		t.Fatal(err)
	}
	board.ID = "38c5ef91-00fb-4e7f-88ec-ff41b4d92655"
	setup.MapID = board.ID
	const preservedID = "2ec99265-9375-4292-a3e0-df89aa0f1496"
	for index := range board.Regions {
		if board.Regions[index].ID == "d" {
			board.Regions[index].ID = preservedID
		}
	}
	for index := range board.Connections {
		if board.Connections[index].From == "d" {
			board.Connections[index].From = preservedID
		}
	}
	mapJSON, err := json.Marshal(board)
	if err != nil {
		t.Fatal(err)
	}
	setupJSON, err := json.Marshal(setup)
	if err != nil {
		t.Fatal(err)
	}
	judge, err := LoadMap(mapJSON, setupJSON, nil)
	if err != nil {
		t.Fatal(err)
	}
	if !judge.Graph().Has(godip.Province(preservedID)) {
		t.Fatal("adapteren endret eller mistet en stabil UUID-region-ID")
	}
	result, err := Resolve(mapJSON, setupJSON, Request{Position: &Position{
		Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"},
		Units: map[string]Unit{preservedID: {Nation: "Red", Type: "Army"}},
	}, Orders: []Order{{Kind: "move", From: preservedID, To: "b"}}})
	if err != nil {
		t.Fatal(err)
	}
	if result.Units["b"].Nation != "Red" {
		t.Fatalf("lovlig trekk fra UUID-region feilet: %+v", result)
	}
}

func TestNamedCoastAlwaysNeedsExplicitFleetLocation(t *testing.T) {
	var board MapDefinition
	if err := json.Unmarshal(fixture(t, "small", "map.json"), &board); err != nil {
		t.Fatal(err)
	}
	for index := range board.Regions {
		if board.Regions[index].ID == "port" {
			board.Regions[index].Coasts = []string{"north"}
		}
	}
	kept := board.Connections[:0]
	for _, connection := range board.Connections {
		if connection.From != "port/south" {
			kept = append(kept, connection)
		}
	}
	board.Connections = kept
	mapJSON, err := json.Marshal(board)
	if err != nil {
		t.Fatal(err)
	}
	judge, err := LoadMap(mapJSON, fixture(t, "small", "setup.json"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if judge.Graph().Flags("port")[godip.Sea] || !judge.Graph().Flags("port")[godip.Land] {
		t.Fatal("regionens felles node skal bare ta hærer når en flåtekyst er definert")
	}
	position := &Position{Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"}, Units: map[string]Unit{
		"port": {Nation: "Red", Type: "Fleet"},
	}}
	if _, err := LoadMap(mapJSON, fixture(t, "small", "setup.json"), position); err == nil {
		t.Fatal("flåte på felles regionnode skulle kreve port/north")
	}
	position.Units = map[string]Unit{"port/north": {Nation: "Red", Type: "Fleet"}}
	if _, err := LoadMap(mapJSON, fixture(t, "small", "setup.json"), position); err != nil {
		t.Fatal(err)
	}
	for index := range board.Connections {
		if board.Connections[index].From == "port/north" {
			board.Connections[index].From = "port"
		}
	}
	mapJSON, err = json.Marshal(board)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := LoadMap(mapJSON, fixture(t, "small", "setup.json"), nil); err == nil {
		t.Fatal("flåteforbindelse på felles regionnode skulle kreve navngitt kyst")
	}
}

func TestStableIDValidationStillRejectsUnsafeLocationSyntax(t *testing.T) {
	for _, input := range []string{"", "../map", "a/b", "A", "øya", "a b", "a|b", "_map", "-map"} {
		if validID(input) {
			t.Errorf("ugyldig ID ble godtatt: %q", input)
		}
	}
	for _, input := range []string{"a", "r30", "3", "38c5ef91-00fb-4e7f-88ec-ff41b4d92655", "island_2"} {
		if !validID(input) {
			t.Errorf("stabil ID ble avvist: %q", input)
		}
	}
}

func fixture(t *testing.T, board, name string) []byte {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("testdata", board, name))
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func resolveSmall(t *testing.T, position Position, inputOrders []Order) Result {
	t.Helper()
	result, err := Resolve(fixture(t, "small", "map.json"), fixture(t, "small", "setup.json"), Request{
		Position: &position,
		Orders:   inputOrders,
	})
	if err != nil {
		t.Fatal(err)
	}
	return result
}

func hasResolution(resolutions map[string]string, text string) bool {
	for _, resolution := range resolutions {
		if strings.Contains(resolution, text) {
			return true
		}
	}
	return false
}
