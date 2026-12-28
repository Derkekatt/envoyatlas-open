package bridge

import (
	"fmt"
	"maps"

	"github.com/zond/godip"
	"github.com/zond/godip/state"
	"github.com/zond/godip/variants/classical"
)

// maxSamples keeps one request within a predictable time.
const maxSamples = 5000

// Simulation tries many order sets on the same movement phase and scores the
// outcome for every nation. The computer player of the practice games
// (home/computer_player.py) uses it to compare plans. It never changes a game,
// and only knows the public position and the plans it is given.
type Simulation struct {
	// Nations gives the order of the columns in Samples and in the scores.
	Nations []string `json:"nations"`
	// Plans holds alternative order sets: Plans[nation][plan] is a list of orders.
	Plans [][][]Order `json:"plans"`
	// Samples says which plan each nation uses in each attempt.
	Samples [][]int `json:"samples"`
	// Values[nation]["Army|location"] is the worth of having such a unit there.
	Values []map[string]float64 `json:"values"`
	// Influence["Army|location"][centre] is how much such a unit counts for
	// taking or holding that supply centre in the following phases.
	Influence map[string]map[string]float64 `json:"influence"`
	// OwnerInfluence counts for the owner of a centre without units nearby.
	OwnerInfluence float64 `json:"owner_influence"`
	// CenterValue is the worth of a centre that a nation is sure to have.
	CenterValue float64 `json:"center_value"`
	// Settles is true when standing in a centre after this phase takes it.
	Settles bool `json:"settles"`
	// OwnDislodged and OthersDislodged are added per unit forced to retreat.
	OwnDislodged    float64 `json:"own_dislodged"`
	OthersDislodged float64 `json:"others_dislodged"`
}

// SimulationResult has one row per sample and one score per nation.
type SimulationResult struct {
	Scores [][]float64 `json:"scores"`
}

func (simulation Simulation) check() error {
	if len(simulation.Plans) != len(simulation.Nations) || len(simulation.Values) != len(simulation.Nations) {
		return fmt.Errorf("simulate krever planer og verdier for hvert land")
	}
	if len(simulation.Samples) > maxSamples {
		return fmt.Errorf("simulate tar høyst %d forsøk", maxSamples)
	}
	for _, sample := range simulation.Samples {
		if len(sample) != len(simulation.Nations) {
			return fmt.Errorf("hvert forsøk må velge én plan per land")
		}
		for nation, plan := range sample {
			if plan < 0 || plan >= len(simulation.Plans[nation]) {
				return fmt.Errorf("ukjent plan %d", plan)
			}
		}
	}
	return nil
}

// Simulate loads the board once and resolves the phase once per sample.
func Simulate(mapJSON, setupJSON []byte, request Request, simulation Simulation) (SimulationResult, error) {
	if request.Position == nil || request.Position.Phase.Type != string(godip.Movement) {
		return SimulationResult{}, fmt.Errorf("simulate krever en bevegelsesfase")
	}
	if err := simulation.check(); err != nil {
		return SimulationResult{}, err
	}
	start, err := LoadMap(mapJSON, setupJSON, request.Position)
	if err != nil {
		return SimulationResult{}, err
	}
	// GoDip itself turns an order that is illegal in this position into a hold.
	plans := make([][]map[godip.Province]godip.Adjudicator, len(simulation.Plans))
	for nation, alternatives := range simulation.Plans {
		plans[nation] = make([]map[godip.Province]godip.Adjudicator, len(alternatives))
		for index, inputs := range alternatives {
			plan := make(map[godip.Province]godip.Adjudicator, len(inputs))
			for _, input := range inputs {
				unit, _, found := start.Unit(godip.Province(input.From))
				if !found || string(unit.Nation) != simulation.Nations[nation] {
					return SimulationResult{}, fmt.Errorf("planen gir ordre til en enhet landet ikke har: %q", input.From)
				}
				order, err := makeOrder(input)
				if err != nil {
					return SimulationResult{}, err
				}
				plan[godip.Province(input.From)] = protectBlockedOrder(order, start.Graph())
			}
			plans[nation][index] = plan
		}
	}
	result := SimulationResult{Scores: make([][]float64, 0, len(simulation.Samples))}
	for _, sample := range simulation.Samples {
		// Dump returns the state's own maps, so every attempt needs its own copy.
		judge := state.New(start.Graph(), start.Phase(), classical.BackupRule, nil, nil)
		units, centers, dislodged, dislodgers, bounces, _ := start.Dump()
		judge.Load(maps.Clone(units), maps.Clone(centers), maps.Clone(dislodged), maps.Clone(dislodgers),
			maps.Clone(bounces), make(map[godip.Province]godip.Adjudicator))
		for nation, plan := range sample {
			for from, order := range plans[nation][plan] {
				if err := judge.SetOrder(from, order); err != nil {
					return SimulationResult{}, err
				}
			}
		}
		if err := judge.Next(); err != nil {
			return SimulationResult{}, err
		}
		result.Scores = append(result.Scores, simulation.score(judge))
	}
	return result, nil
}

// score adds up what each nation is likely to own soon, how well its units are
// placed and which units were dislodged. A centre is shared between the
// nations that can reach it by the square of their influence, so two units
// against one count as four against one.
func (simulation Simulation) score(judge *state.State) []float64 {
	scores := make([]float64, len(simulation.Nations))
	column := make(map[godip.Nation]int, len(simulation.Nations))
	for index, nation := range simulation.Nations {
		column[godip.Nation(nation)] = index
	}
	units, owners := judge.Units(), judge.SupplyCenters()
	if simulation.Settles {
		for location, unit := range units {
			if _, isCenter := owners[location.Super()]; isCenter {
				owners[location.Super()] = unit.Nation
			}
		}
	}
	influence := make(map[string][]float64, len(owners))
	for location, owner := range owners {
		row := make([]float64, len(simulation.Nations))
		if index, known := column[owner]; known {
			row[index] = simulation.OwnerInfluence
		}
		influence[string(location)] = row
	}
	for location, unit := range units {
		index, known := column[unit.Nation]
		if !known {
			continue
		}
		key := string(unit.Type) + "|" + string(location)
		scores[index] += simulation.Values[index][key]
		for center, weight := range simulation.Influence[key] {
			if row, isCenter := influence[center]; isCenter {
				row[index] += weight
			}
		}
	}
	for _, row := range influence {
		total := 0.0
		for _, weight := range row {
			total += weight * weight
		}
		if total > 0 {
			for index, weight := range row {
				scores[index] += simulation.CenterValue * weight * weight / total
			}
		}
	}
	for _, unit := range judge.Dislodgeds() {
		for index, nation := range simulation.Nations {
			if string(unit.Nation) == nation {
				scores[index] += simulation.OwnDislodged
			} else {
				scores[index] += simulation.OthersDislodged
			}
		}
	}
	return scores
}
