package bridge

import (
	"encoding/json"
	"slices"
	"testing"

	"github.com/zond/godip"
	"github.com/zond/godip/graph"
)

// A civil war: Red and Blue both have the capital as a home centre, and it is
// the only one Blue has. Gold comes from outside.
//
//	hill - valley - red_home - field - capital - road - gold_home
//	                                      |
//	                                     bay (sea) - port/north (also Red's)
func civilWar(t *testing.T) ([]byte, []byte, Position) {
	t.Helper()
	army, fleet := []string{"army"}, []string{"fleet"}
	board := MapDefinition{SchemaVersion: 1, ID: "civil-war", Version: 1,
		Regions: []Region{{ID: "hill", Terrain: "land"}, {ID: "valley", Terrain: "land"},
			{ID: "red_home", Terrain: "land", SupplyCenter: true}, {ID: "field", Terrain: "land"},
			{ID: "capital", Terrain: "coast", SupplyCenter: true}, {ID: "road", Terrain: "land"},
			{ID: "gold_home", Terrain: "land", SupplyCenter: true}, {ID: "bay", Terrain: "sea"},
			{ID: "port", Terrain: "coast", SupplyCenter: true, Coasts: []string{"north", "south"}}},
		Connections: []Connection{{From: "hill", To: "valley", Modes: army}, {From: "valley", To: "red_home", Modes: army},
			{From: "red_home", To: "field", Modes: army}, {From: "field", To: "capital", Modes: army},
			{From: "capital", To: "road", Modes: army}, {From: "road", To: "gold_home", Modes: army},
			{From: "capital", To: "bay", Modes: fleet}, {From: "port/north", To: "bay", Modes: fleet}}}
	setup := SetupDefinition{ID: "civil-war-setup", MapID: board.ID, MapVersion: 1, Nations: []string{"Red", "Blue", "Gold"},
		Homes: map[string][]string{"Red": {"red_home", "port", "capital"}, "Blue": {"capital"}, "Gold": {"gold_home"}}}
	raw, _ := json.Marshal(board)
	seed, _ := json.Marshal(setup)
	return raw, seed, Position{Phase: Phase{Year: 1901, Season: "Fall", Type: "Adjustment"}, Units: map[string]Unit{},
		SupplyCenters: map[string]string{"red_home": "Neutral", "capital": "Neutral", "gold_home": "Neutral", "port": "Neutral"}}
}

func TestOnlyTheOwnerBuildsInASharedHomeCentre(t *testing.T) {
	board, setup, _ := civilWar(t)
	for _, tc := range []struct {
		name, owner, unitType string
		units                 map[string]Unit
		want                  bool
	}{
		{"the first country", "Red", "Army", nil, true},
		{"the other country", "Blue", "Army", nil, true},
		{"a fleet, for it lies by the sea", "Blue", "Fleet", nil, true},
		{"a country without the home centre holds it", "Gold", "Army", nil, false},
		{"nobody holds it", "Neutral", "Army", nil, false},
		{"its own unit stands there", "Blue", "Army", map[string]Unit{"capital": {Nation: "Blue", Type: "Army"}}, false},
		{"the other country stands there", "Blue", "Army", map[string]Unit{"capital": {Nation: "Red", Type: "Army"}}, false},
		{"a foreign fleet stands there", "Red", "Army", map[string]Unit{"capital": {Nation: "Gold", Type: "Fleet"}}, false},
		{"no surplus", "Blue", "Army", map[string]Unit{"road": {Nation: "Blue", Type: "Army"}}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, _, position := civilWar(t)
			// Red and Gold can also have a unit elsewhere, or in the capital.
			position.SupplyCenters["red_home"], position.SupplyCenters["gold_home"] = "Red", "Gold"
			position.SupplyCenters["capital"] = tc.owner
			for place, unit := range tc.units {
				position.Units[place] = unit
			}
			request := Request{Position: &position, Orders: []Order{{Kind: "build", From: "capital", UnitType: tc.unitType}}}
			checked, err := Validate(board, setup, request)
			if err != nil || (checked.Validations["capital"] == "OK") != tc.want {
				t.Fatalf("wrong answer before the phase: %+v %v", checked.Validations, err)
			}
			result, err := Resolve(board, setup, request)
			if err != nil {
				t.Fatal(err)
			}
			if tc.want {
				if result.Units["capital"] != (Unit{Nation: tc.owner, Type: tc.unitType}) {
					t.Fatalf("the owner did not get the unit: %+v", result.Units)
				}
			} else if result.Units["capital"] != tc.units["capital"] || len(result.Units) != len(tc.units) {
				t.Fatalf("a unit came from nowhere: %+v", result.Units)
			}
		})
	}
}

func TestSharedHomeCentreDoesNotOpenOtherCentres(t *testing.T) {
	board, setup, position := civilWar(t)
	position.SupplyCenters["port"], position.SupplyCenters["red_home"] = "Blue", "Blue"
	checked, err := Validate(board, setup, Request{Position: &position, Orders: []Order{
		{Kind: "build", From: "port/north", UnitType: "Fleet"}, {Kind: "build", From: "red_home", UnitType: "Army"}}})
	if err != nil || checked.Validations["port/north"] == "OK" || checked.Validations["red_home"] == "OK" {
		t.Fatalf("Blue only shares the capital: %+v %v", checked.Validations, err)
	}
}

func TestEveryCountryWithASharedHomeCentreIsInTheGame(t *testing.T) {
	board, setup, position := civilWar(t)
	judge, err := LoadMap(board, setup, &position)
	if err != nil {
		t.Fatal(err)
	}
	nations := judge.Graph().Nations()
	slices.Sort(nations)
	if !slices.Equal(nations, []godip.Nation{"Blue", "Gold", "Red"}) {
		t.Fatalf("a country is missing or counted twice: %v", nations)
	}
	homes := judge.Graph().SCs("Red")
	slices.Sort(homes)
	if !slices.Equal(homes, []godip.Province{"capital", "port", "red_home"}) || !slices.Equal(judge.Graph().SCs("Blue"), []godip.Province{"capital"}) {
		t.Fatalf("wrong home centres: %v %v", homes, judge.Graph().SCs("Blue"))
	}

	// Blue has no home centre of its own. It must still disband when it has too many units.
	position.SupplyCenters["capital"] = "Blue"
	position.Units = map[string]Unit{"road": {Nation: "Blue", Type: "Army"}, "gold_home": {Nation: "Blue", Type: "Army"}}
	result, err := Resolve(board, setup, Request{Position: &position})
	if err != nil || len(result.Units) != 1 || result.Units["road"].Nation != "Blue" {
		t.Fatalf("the unit farthest from the capital should go: %+v %v", result.Units, err)
	}
}

// A country that does not say which units it disbands, loses the ones farthest
// from home. The road is one move from the capital and three from red_home, and
// the hill is two moves from red_home.
func TestSharedHomeCentreCountsWhenAUnitIsRemoved(t *testing.T) {
	board, setup, position := civilWar(t)
	position.SupplyCenters["red_home"] = "Red"
	position.Units = map[string]Unit{"road": {Nation: "Red", Type: "Army"}, "hill": {Nation: "Red", Type: "Army"}}
	var alone SetupDefinition
	if err := json.Unmarshal(setup, &alone); err != nil {
		t.Fatal(err)
	}
	alone.Homes["Red"] = []string{"red_home"}
	withoutCapital, _ := json.Marshal(alone)
	for stays, seed := range map[string][]byte{"road": setup, "hill": withoutCapital} {
		result, err := Resolve(board, seed, Request{Position: &position})
		if err != nil || len(result.Units) != 1 || result.Units[stays].Nation != "Red" {
			t.Fatalf("the army in %s should stay: %+v %v", stays, result.Units, err)
		}
	}
}

func TestNobodyOwnsASharedHomeCentreUntilTheSetupSaysSo(t *testing.T) {
	board, setup, _ := civilWar(t)
	start, err := Initialize(board, setup)
	if err != nil || start.SupplyCenters["capital"] != "Neutral" || start.SupplyCenters["red_home"] != "Red" {
		t.Fatalf("wrong owners at the start: %+v %v", start.SupplyCenters, err)
	}
	var seed SetupDefinition
	if err := json.Unmarshal(setup, &seed); err != nil {
		t.Fatal(err)
	}
	seed.SupplyCenters = map[string]string{"capital": "Blue"}
	raw, _ := json.Marshal(seed)
	start, err = Initialize(board, raw)
	if err != nil || start.SupplyCenters["capital"] != "Blue" {
		t.Fatalf("the setup decides who has it first: %+v %v", start.SupplyCenters, err)
	}
}

// Imperial Diplomacy: a country that cores the capital takes the right from
// all the others, also from those who shared it.
func TestCoringTakesASharedHomeCentreFromEverybodyElse(t *testing.T) {
	board, setup, position := civilWar(t)
	build := func(owner string, cored, revoked map[string][]string) bool {
		position.SupplyCenters["capital"] = owner
		checked, err := Validate(board, setup, Request{Position: &position, CoredHomes: cored, RevokedHomes: revoked,
			Orders: []Order{{Kind: "build", From: "capital", UnitType: "Army"}}})
		if err != nil {
			t.Fatal(err)
		}
		return checked.Validations["capital"] == "OK"
	}
	cored, revoked := map[string][]string{"Gold": {"capital"}}, map[string][]string{"Red": {"capital"}, "Blue": {"capital"}}
	if !build("Gold", cored, revoked) || build("Red", cored, revoked) || build("Blue", cored, revoked) {
		t.Fatal("only the country that cored the capital can build there")
	}
	// Blue cores it back. Red, who shared it, has still lost it.
	revoked = map[string][]string{"Red": {"capital"}}
	if !build("Blue", nil, revoked) || build("Red", nil, revoked) {
		t.Fatal("Blue should have its home centre back, and Red not")
	}
}

func TestSharedHomeCentresWorkInTheOtherOperations(t *testing.T) {
	board, setup, position := civilWar(t)
	position.Phase = Phase{Year: 1901, Season: "Spring", Type: "Movement"}
	position.Units = map[string]Unit{"road": {Nation: "Blue", Type: "Army"}, "gold_home": {Nation: "Gold", Type: "Army"}}
	orders := []Order{{Kind: "move", From: "road", To: "capital"}, {Kind: "hold", From: "gold_home"}}
	battles, err := DecideBattles(board, setup, Request{Position: &position, Orders: orders}, BattleAnswers{})
	if err != nil || battles.Waiting || battles.Units["capital"].Nation != "Blue" {
		t.Fatalf("battles: %+v %v", battles, err)
	}
	scores, err := Simulate(board, setup, Request{Position: &position}, Simulation{Nations: []string{"Blue"},
		Plans: [][][]Order{{orders[:1]}}, Samples: [][]int{{0}}, Values: []map[string]float64{{"Army|capital": 3}}})
	if err != nil || len(scores.Scores) != 1 || scores.Scores[0][0] != 3 {
		t.Fatalf("simulate: %+v %v", scores, err)
	}
}

func TestABoardWithoutSharedHomeCentresIsUnchanged(t *testing.T) {
	judge, err := LoadMap(fixture(t, "small", "map.json"), fixture(t, "small", "setup.json"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, plain := judge.Graph().(*graph.Graph); !plain {
		t.Fatalf("an ordinary board should be GoDip's own graph, not %T", judge.Graph())
	}
}
