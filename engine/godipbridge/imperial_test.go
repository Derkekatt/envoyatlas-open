package bridge

import "testing"

// Imperial Diplomacy: coring another country's home centre takes its build
// right over. The original owner cannot build there even while owning it
// again, until it cores the centre back (an earned core of the builder wins).
func TestRevokedHomeBlocksOriginalOwnerUntilRecoredAndTakeoverBuilds(t *testing.T) {
	board, setup, position := coringBuildFixture(t)
	build := Request{Position: &position, Orders: []Order{{Kind: "build", From: "blue_home", UnitType: "Army"}}}

	checked, err := Validate(board, setup, build)
	if err != nil || checked.Validations["blue_home"] != "OK" {
		t.Fatalf("ordinary original home should be buildable: %+v %v", checked, err)
	}
	build.RevokedHomes = map[string][]string{"Blue": {"blue_home"}}
	checked, err = Validate(board, setup, build)
	if err != nil || checked.Validations["blue_home"] == "OK" {
		t.Fatalf("revoked home still buildable: %+v %v", checked, err)
	}
	result, err := Resolve(board, setup, build)
	if err != nil || len(result.Units) != 0 || result.Resolutions["blue_home"] == "OK" {
		t.Fatalf("revoked build must be dropped before adjudication: %+v %v", result, err)
	}

	build.CoredHomes = map[string][]string{"Blue": {"blue_home"}}
	checked, err = Validate(board, setup, build)
	if err != nil || checked.Validations["blue_home"] != "OK" {
		t.Fatalf("re-cored home should restore the right: %+v %v", checked, err)
	}

	position.SupplyCenters["blue_home"] = "Red"
	takeover := Request{Position: &position, Orders: []Order{{Kind: "build", From: "blue_home", UnitType: "Army"}},
		CoredHomes: map[string][]string{"Red": {"blue_home"}}, RevokedHomes: map[string][]string{"Blue": {"blue_home"}}}
	result, err = Resolve(board, setup, takeover)
	if err != nil || result.Units["blue_home"] != (Unit{Nation: "Red", Type: "Army"}) {
		t.Fatalf("taker should build on the taken centre: %+v %v", result, err)
	}
	judge, err := LoadMap(board, setup, &position)
	if err != nil || string(*judge.Graph().SC("blue_home")) != "Blue" {
		t.Fatal("original graph homes must stay unchanged", err)
	}
}

func TestRevokedHomesRejectMalformedLists(t *testing.T) {
	board, setup, position := coringBuildFixture(t)
	for _, homes := range []map[string][]string{{"Unknown": {"blue_home"}}, {"Blue": {"port/north"}}, {"Blue": {"sea"}},
		{"Blue": {"plain"}}, {"Blue": {"blocked"}}, {"Blue": {"missing"}}, {"Blue": {"blue_home", "blue_home"}}} {
		for _, resolve := range []bool{false, true} {
			request := Request{Position: &position, RevokedHomes: homes}
			var err error
			if resolve {
				_, err = Resolve(board, setup, request)
			} else {
				_, err = Validate(board, setup, request)
			}
			if err == nil {
				t.Fatalf("malformed revoked rights accepted: %+v", homes)
			}
		}
	}
}
