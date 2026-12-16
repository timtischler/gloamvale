# Gloamvale — Rules

*Gloamvale* is a one-night hidden-role deduction game for 3–10 players. It
belongs to the folk "werewolf / mafia" family. This document is the single
source of truth for the engine in `src/gloamvale/`. Every rule here has a
matching test in `tests/`.

The game lasts one night and one day. At night some players secretly look at
and move role cards. During the day everyone talks, then everyone votes once.
The vote decides who wins.

---

## 1. Components

- **Role cards**: one per player, plus **3 extra cards** placed face down in
  the middle of the table. These are the **center cards**, numbered 1–3.
- The **deck** for a game is a list of `players + 3` roles. It is chosen
  before the game and is **public**: everyone knows which roles are in play,
  but not who holds them or which three are in the center.
- A **moderator** runs the game. In Gloamvale the moderator is a
  deterministic program. It shuffles with a seeded random number generator,
  calls each night role in a fixed order, applies the card moves, and counts
  the vote. It never plays for a side.

Deck limits: at most 2 Werewolves, 2 Masons and 3 Villagers. Every other role
appears at most once.

## 2. Teams

Which team you are on depends only on the card in front of you **at the end of
the night**, not the card you were dealt.

| Team | Roles |
|---|---|
| Village | Villager, Hunter, Mason, Seer, Robber, Troublemaker, Drunk, Insomniac |
| Werewolf | Werewolf, Minion |
| Tanner (alone) | Tanner |

A Doppelganger card counts as whichever role it copied (see §4.1). If a
Doppelganger card was never used to copy anything, its holder is on the
Village team with no ability. This can only happen if the card started in the
center and a Drunk later took it.

## 3. Setup

1. The moderator shuffles the deck (seeded), deals one card to each player
   in seat order, and puts the remaining 3 cards in the center.
2. Each player privately looks at their own card. This is their
   **starting role**. Who wakes up at night depends only on starting roles.

## 4. Night

The moderator calls these roles in this order. A role whose card is in the
center still gets called, so nobody can tell it is missing, but nobody acts.

| # | Role | What happens |
|---|---|---|
| 1 | Doppelganger | Looks at one other player's card and becomes that role. See §4.1. |
| 2 | Werewolves | All Werewolves (including a Doppelganger-Werewolf) learn who the other Werewolves are. If exactly one player wakes, that **lone wolf** may look at one center card. |
| 3 | Minion | Learns which players are Werewolves. The Werewolves do not learn who the Minion is. A Doppelganger-Minion also wakes now. |
| 4 | Masons | Every Mason (including a Doppelganger-Mason) learns who the other Masons are. |
| 5 | Seer | May look at one other player's card, **or** at two center cards, **or** do nothing. |
| 6 | Robber | May swap their card with another player's card, then looks at their new card. The Robber is now that role. The robbed player is now the Robber, but doesn't know it. |
| 7 | Troublemaker | May swap the cards of two **other** players without looking at them. |
| 8 | Drunk | **Must** swap their card with one center card, without looking at it. |
| 9 | Insomniac | Looks at their own card at the end of the night to see if it changed. |
| 9b | Doppelganger-Insomniac | If the Doppelganger copied the Insomniac, it now looks at its own card. |

Fixed points:

- **Actions follow starting roles.** If your Insomniac card was stolen, you
  still wake as the Insomniac, and you see the card you hold now.
- **A new card gives you no new action.** A Robber who steals a Seer card
  does not get a Seer look. It plays as a Seer from now on for teams and the
  vote, but its night is over.
- **Looking shows the card's face.** A Seer, Robber or Insomniac who looks at
  a Doppelganger card sees "Doppelganger", not the role it copied.
- "Another player" never means yourself.

### 4.1 Doppelganger

The Doppelganger wakes first. It looks at one other player's card and becomes
a copy of that role for the rest of the game: same team, same win condition,
same ability.

- **Seer, Robber, Troublemaker, Drunk**: it performs that action right away,
  during its own turn, before the other roles wake.
- **Werewolf**: it wakes with the Werewolves and is one of them. **Minion**: it
  wakes with the Minion. **Mason**: it wakes with the Masons.
- **Insomniac**: it wakes again after the real Insomniac (row 9b).
- **Villager, Hunter, Tanner**: nothing at night. It still has that role's
  ability or win condition.
- **The copy stays with the Doppelganger card.** If someone later moves that
  card, its new holder is the copied role. For example, a Robber who steals a
  Doppelganger-Werewolf card is now a Werewolf, even though it saw the word
  "Doppelganger".

## 5. Day

1. **Discussion.** Players talk in a set number of rounds (default 3). In
   every round each player gets one statement. The moderator picks a seeded
   starting seat and goes around the table, and each new round starts one
   seat later. Players may claim anything and may lie. Nobody may show their
   card.
2. **Vote.** Every player secretly votes for one **other** player. All votes
   are revealed at once.

## 6. Who dies

- If no player gets more than one vote, **nobody dies**.
- Otherwise, the player with the most votes dies. If several players tie for
  the most votes, **all of them die**.
- **Hunter**: if a player whose final role is Hunter dies, the player that
  Hunter voted for also dies. This repeats if that player is also a Hunter
  (possible through the Doppelganger).

## 7. Who wins

A **Werewolf is in play** if at least one player's final role is Werewolf.

**If a Werewolf is in play:**

- **Village** wins if at least one Werewolf dies. Other deaths don't matter.
- **Werewolf team** (Werewolves and Minion) wins if no Werewolf dies and no
  Tanner dies. It still wins if the Minion dies.

**If no Werewolf is in play** (every Werewolf card is in the center):

- **Village** wins if nobody dies, or if the only players who die are Minions.
- **Minion** wins if at least one non-Minion player dies and no Tanner dies.

**Tanner**, in either case, wins if and only if the Tanner dies. A Tanner's
death means the Werewolf team cannot win. A Tanner win can happen alongside a
Village win (for example, a Werewolf and the Tanner both die).

More than one team can win, and sometimes nobody wins.

### 7.1 Rulings for edge cases

Where the folk rules are vague, this game decides:

1. **Only the Minion dies, and no Werewolf is in play.** Village wins. The
   village found the only evil player.
2. **Tanner and the Minion's target both die, and no Werewolf is in play.**
   The Tanner wins and the Minion does not (Tanner death blocks the Werewolf
   team, §7).
3. **A Doppelganger card nobody copied with** (started in the center, taken
   by the Drunk): its holder is Village with no ability.
4. **A vote nobody can count** (an agent's reply fails): the moderator casts a
   seeded-random legal vote for that player and records that it did so. A
   failed night choice is handled the same way. A required action (Drunk,
   Doppelganger) gets a random legal choice. An optional action is skipped.

## 8. Role reference

| Role | Team | Night | Notes |
|---|---|---|---|
| Doppelganger | copied role | 1 | Copies another player's role. |
| Werewolf | Werewolf | 2 | Learns the other Werewolves. A lone wolf may look at one center card. |
| Minion | Werewolf | 3 | Learns the Werewolves. Wins with them, even if it dies. |
| Mason | Village | 4 | Learns the other Masons. |
| Seer | Village | 5 | Looks at 1 player card or 2 center cards. |
| Robber | Village → new card's team | 6 | Takes another player's card and looks at it. |
| Troublemaker | Village | 7 | Swaps two other players' cards without looking. |
| Drunk | Village → new card's team | 8 | Swaps with a center card without looking. |
| Insomniac | Village | 9 | Checks own card at the end of the night. |
| Villager | Village | — | No ability. |
| Hunter | Village | — | If killed, takes their vote target down too. |
| Tanner | Tanner | — | Wants to die. |

## 9. Suggested decks

Use `players + 3` cards. A good default always has 2 Werewolves and a Seer,
then adds roles from this list in order until the count is right:

`Werewolf, Werewolf, Seer, Robber, Troublemaker, Villager, Drunk, Insomniac,
Minion, Mason, Mason, Hunter, Tanner, Doppelganger, Villager, Villager`

The engine's `recommended_deck(n)` follows that list. Masons are added only as a
pair: if just one slot is left when the Masons come up, both are skipped. A
config may list any legal deck instead.
