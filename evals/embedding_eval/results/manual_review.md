# Manual review of `embeddinggemma-300m` neighbour lists (#20)

One reviewer (the Kiro agent, an LLM) scored each anchor's top-5 list from `neighbours.md`, 0 to 5:
how many of the five titles it would recommend to someone who loved the anchor.

- **Round 1 (variants a–e):** blind. For each anchor a script shuffled the five lists and hid their labels; scores were recorded before unmasking.
- **Round 2 (variant f vs a):** not blind in practice. The reviewer recognised the variant a lists from round 1 and gave them the same scores on all 73 anchors, so it knew which list was f, and it had predicted f would score 3.6–3.8.
- The Severance and Drive lists had been seen with labels before round 1.

| variant | mean /5 |
| --- | ---: |
| a | 3.67 |
| b | 3.68 |
| c | 3.40 |
| d | 3.42 |
| e | 3.59 |
| f | 3.88 |

Variants: a = genres, keywords, director; b = production #4 text (name, year, a, overview); c = LLM profile; d = profile + genres; e = a + overview; f = profile + a.

| anchor | a | b | c | d | e | f |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mean Girls (2004) | 3 | 4 | 5 | 5 | 2 | 4 |
| Elf (2003) | 5 | 3 | 5 | 5 | 4 | 5 |
| Memories of Murder (2003) | 5 | 4 | 4 | 3 | 5 | 4 |
| The Grand Budapest Hotel (2014) | 3 | 2 | 1 | 1 | 5 | 4 |
| Spirited Away (2001) | 5 | 5 | 4 | 3 | 5 | 5 |
| The Chaser (2008) | 4 | 5 | 1 | 1 | 5 | 4 |
| Lost in Translation (2003) | 0 | 2 | 4 | 4 | 1 | 4 |
| Thelma & Louise (1991) | 3 | 4 | 4 | 3 | 4 | 3 |
| Ocean's Eleven (2001) | 3 | 5 | 4 | 4 | 3 | 4 |
| Blue Ruin (2014) | 2 | 3 | 2 | 3 | 2 | 4 |
| Amélie (2001) | 2 | 3 | 2 | 2 | 2 | 3 |
| Zodiac (2007) | 4 | 5 | 2 | 2 | 5 | 5 |
| The Maze Runner (2014) | 4 | 4 | 2 | 3 | 3 | 3 |
| Coherence (2014) | 5 | 4 | 3 | 3 | 5 | 4 |
| Whiplash (2014) | 4 | 4 | 2 | 2 | 4 | 2 |
| Badlands (1973) | 4 | 5 | 3 | 4 | 4 | 5 |
| La La Land (2016) | 4 | 3 | 3 | 4 | 3 | 2 |
| Green Room (2016) | 3 | 3 | 0 | 0 | 4 | 1 |
| Arrival (2016) | 5 | 2 | 2 | 3 | 4 | 4 |
| Blade Runner 2049 (2017) | 4 | 4 | 4 | 4 | 3 | 3 |
| Paddington 2 (2017) | 4 | 5 | 5 | 5 | 4 | 5 |
| Get Out (2017) | 3 | 3 | 4 | 3 | 3 | 4 |
| Dune (2021) | 5 | 4 | 5 | 5 | 4 | 5 |
| Uncut Gems (2019) | 4 | 3 | 2 | 2 | 3 | 4 |
| Hereditary (2018) | 3 | 3 | 3 | 3 | 4 | 3 |
| Parasite (2019) | 2 | 3 | 3 | 3 | 2 | 2 |
| Free Solo (2018) | 5 | 5 | 5 | 5 | 5 | 5 |
| Bodies Bodies Bodies (2022) | 5 | 5 | 5 | 5 | 5 | 5 |
| Knives Out (2019) | 4 | 4 | 5 | 5 | 4 | 5 |
| The Vast of Night (2019) | 1 | 3 | 3 | 4 | 5 | 3 |
| Drive (2011) | 4 | 3 | 3 | 3 | 4 | 4 |
| Past Lives (2023) | 2 | 5 | 4 | 3 | 4 | 4 |
| Oldboy (2003) | 5 | 4 | 4 | 4 | 4 | 5 |
| Before Sunrise (1995) | 1 | 2 | 4 | 4 | 3 | 4 |
| Mad Max: Fury Road (2015) | 5 | 4 | 5 | 5 | 4 | 5 |
| Memento (2000) | 4 | 2 | 4 | 5 | 4 | 4 |
| Home Alone (1990) | 5 | 5 | 3 | 3 | 5 | 4 |
| Little Miss Sunshine (2006) | 3 | 2 | 4 | 5 | 3 | 4 |
| Se7en (1995) | 3 | 3 | 4 | 4 | 3 | 3 |
| Superbad (2007) | 4 | 3 | 5 | 5 | 4 | 5 |
| Toy Story (1995) | 5 | 5 | 2 | 2 | 5 | 5 |
| The Raid (2012) | 5 | 4 | 5 | 5 | 5 | 5 |
| Heat (1995) | 5 | 4 | 3 | 2 | 4 | 5 |
| Coming to America (1988) | 4 | 5 | 1 | 2 | 3 | 3 |
| Dash & Lily (2020) | 5 | 5 | 5 | 5 | 3 | 4 |
| The Bear (2022) | 5 | 4 | 4 | 4 | 4 | 4 |
| Breaking Bad (2008) | 5 | 4 | 4 | 4 | 5 | 5 |
| House of Cards (2013) | 5 | 3 | 5 | 5 | 4 | 5 |
| Attack on Titan (2013) | 4 | 5 | 3 | 3 | 5 | 4 |
| Scavengers Reign (2023) | 1 | 2 | 4 | 4 | 1 | 2 |
| The Office (2005) | 5 | 5 | 5 | 5 | 5 | 5 |
| Cowboy Bebop (1998) | 5 | 4 | 4 | 5 | 3 | 5 |
| Black Mirror (2011) | 3 | 5 | 3 | 3 | 4 | 4 |
| True Detective (2014) | 2 | 4 | 3 | 3 | 3 | 4 |
| Brooklyn Nine-Nine (2013) | 4 | 5 | 4 | 4 | 4 | 3 |
| The Leftovers (2014) | 3 | 2 | 2 | 3 | 2 | 2 |
| Fargo (2014) | 5 | 4 | 2 | 2 | 3 | 4 |
| BoJack Horseman (2014) | 3 | 4 | 2 | 2 | 2 | 2 |
| Mr. Robot (2015) | 4 | 2 | 3 | 3 | 3 | 3 |
| The Expanse (2015) | 3 | 4 | 3 | 3 | 2 | 3 |
| The Crown (2016) | 5 | 4 | 5 | 5 | 4 | 5 |
| Stranger Things (2016) | 4 | 3 | 2 | 2 | 3 | 5 |
| Fleabag (2016) | 4 | 3 | 4 | 3 | 4 | 4 |
| MINDHUNTER (2017) | 5 | 4 | 4 | 4 | 5 | 5 |
| Planet Earth II (2016) | 5 | 5 | 5 | 5 | 5 | 5 |
| Dark (2017) | 4 | 3 | 3 | 2 | 3 | 2 |
| Succession (2018) | 1 | 3 | 3 | 3 | 1 | 3 |
| Devs (2020) | 5 | 4 | 3 | 3 | 4 | 4 |
| Andor (2022) | 3 | 3 | 3 | 2 | 5 | 5 |
| Parks and Recreation (2009) | 3 | 5 | 3 | 4 | 5 | 4 |
| Squid Game (2021) | 1 | 2 | 2 | 1 | 1 | 2 |
| Severance (2022) | 0 | 2 | 4 | 4 | 0 | 3 |
| Ted Lasso (2020) | 3 | 3 | 3 | 3 | 2 | 3 |
