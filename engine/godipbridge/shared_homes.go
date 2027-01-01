package bridge

import (
	"slices"

	"github.com/zond/godip"
	"github.com/zond/godip/graph"
)

// sharedHomes is a board where several countries have the same home centre.
//
// It only gives them the right to build there. Who owns the centre is another
// matter, which GoDip keeps in the position: a build always belongs to the
// owner, so a country cannot build in a home centre that somebody else holds.
//
// GoDip's own graph has room for one country in each home centre. It is asked
// about home centres in three situations: when somebody builds (see
// makeOrderWithCoredHomes), when it goes through the countries in the game, and
// when it measures how far the units are from home, because a country has not
// said which ones it disbands. This board gives the right answer to the last
// two. A board without shared home centres is GoDip's graph and nothing else.
type sharedHomes struct {
	*graph.Graph
	countries map[godip.Province][]godip.Nation
}

func (board sharedHomes) SCs(nation godip.Nation) []godip.Province {
	result := board.Graph.SCs(nation)
	for province, nations := range board.countries {
		if slices.Contains(nations, nation) && !slices.Contains(result, province) {
			result = append(result, province)
		}
	}
	return result
}

func (board sharedHomes) Nations() []godip.Nation {
	result := board.Graph.Nations()
	for _, nations := range board.countries {
		for _, nation := range nations {
			if !slices.Contains(result, nation) {
				result = append(result, nation)
			}
		}
	}
	return result
}

// isSharedHome says whether the country is one of several with this home centre.
func isSharedHome(board godip.Graph, province godip.Province, nation godip.Nation) bool {
	shared, found := board.(sharedHomes)
	return found && slices.Contains(shared.countries[province.Super()], nation)
}
