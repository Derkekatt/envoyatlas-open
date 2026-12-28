package bridge

import (
	"testing"
	"time"

	"github.com/zond/godip"
	"github.com/zond/godip/orders"
	"github.com/zond/godip/variants/classical"
)

// These are the published classic-map cases, independent of the editor's
// custom geometry. The analogous generated-map checks live in Django tests.
func TestClassicalNorwaySpainAndStPetersburgCoasts(t *testing.T) {
	for _, test := range []struct {
		from, to godip.Province
		legal    bool
	}{
		{"nwy", "nth", true}, {"nwy", "bar", true},
		{"spa/nc", "mid", true}, {"spa/nc", "wes", false},
		{"spa/sc", "wes", true}, {"spa/nc", "spa/sc", false},
		{"stp/nc", "bar", true}, {"stp/nc", "bot", false},
		{"stp/nc", "fin", false}, {"stp/sc", "bot", true},
	} {
		t.Run(string(test.from)+"_"+string(test.to), func(t *testing.T) {
			judge := classical.Blank(classical.NewPhase(1901, godip.Spring, godip.Movement))
			if err := judge.SetUnits(map[godip.Province]godip.Unit{test.from: {Type: godip.Fleet, Nation: godip.France}}); err != nil {
				t.Fatal(err)
			}
			move := orders.Move(test.from, test.to)
			_, err := move.Validate(judge)
			if (err == nil) != test.legal {
				t.Fatalf("fleet %s -> %s legal=%v: %v", test.from, test.to, test.legal, err)
			}
		})
	}
}

func TestClassicalSupportIntoSpainReachesProvinceNotSpecificCoast(t *testing.T) {
	judge := classical.Blank(classical.NewPhase(1901, godip.Spring, godip.Movement))
	if err := judge.SetUnits(map[godip.Province]godip.Unit{
		"mid":    {Type: godip.Fleet, Nation: godip.France},
		"mar":    {Type: godip.Fleet, Nation: godip.Italy},
		"spa/sc": {Type: godip.Fleet, Nation: godip.England},
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := orders.Move("mar", "spa/nc").Validate(judge); err == nil {
		t.Fatal("Marseilles must not be able to move to Spain's north coast")
	}
	support := orders.SupportMove("mar", "mid", "spa/nc")
	if _, err := support.Validate(judge); err != nil {
		t.Fatalf("support may reach any coast of the destination province: %v", err)
	}
	if err := judge.SetOrder("mar", support); err != nil {
		t.Fatal(err)
	}
	if err := judge.SetOrder("mid", orders.Move("mid", "spa/nc")); err != nil {
		t.Fatal(err)
	}
	if err := judge.Next(); err != nil {
		t.Fatal(err)
	}
	if judge.Units()["spa/nc"].Nation != godip.France {
		t.Fatalf("supported attack into other coast did not succeed: %+v", judge.Units())
	}
	if judge.Dislodgeds()["spa/sc"].Nation != godip.England {
		t.Fatalf("Spain remains one occupied province across both coasts: %+v", judge.Dislodgeds())
	}
}

func TestClassicalBuildAndRetreatUseNamedStPetersburgCoast(t *testing.T) {
	for _, target := range []godip.Province{"stp/nc", "stp/sc"} {
		judge := classical.Blank(classical.NewPhase(1901, godip.Fall, godip.Adjustment))
		judge.SetSupplyCenters(map[godip.Province]godip.Nation{"stp": godip.Russia})
		if _, err := orders.Build(target, godip.Fleet, time.Now()).Validate(judge); err != nil {
			t.Fatalf("a fleet may be built at the chosen home coast %s: %v", target, err)
		}
	}
	for _, test := range []struct {
		target godip.Province
		legal  bool
	}{{"bar", true}, {"bot", false}, {"stp/sc", false}} {
		judge := classical.Blank(classical.NewPhase(1901, godip.Spring, godip.Retreat))
		judge.Load(map[godip.Province]godip.Unit{}, map[godip.Province]godip.Nation{},
			map[godip.Province]godip.Unit{"stp/nc": {Type: godip.Fleet, Nation: godip.Russia}},
			map[godip.Province]godip.Province{}, map[godip.Province]map[godip.Province]bool{},
			map[godip.Province]godip.Adjudicator{})
		_, err := orders.Move("stp/nc", test.target).Validate(judge)
		if (err == nil) != test.legal {
			t.Fatalf("retreat stp/nc -> %s legal=%v: %v", test.target, test.legal, err)
		}
	}
}
