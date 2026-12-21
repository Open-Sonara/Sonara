/**
 * Colors by genre: a small table of 25 genres, each with four colors that read as light on a dark ground.
 * They come from the genre's name in the library, never from the sound: a page says "By genre", not "by what it sounds
 * like". Pure data and one lookup; the engine's core doesn't import it (the app hands the colors in as `PaletteInputs.genre`).
 */

export interface GenreColors {
  id: string;
  label: string;
  colors: [string, string, string, string];
  /** Words of genre names that belong here, as whole words (after `simple`). */
  names: string[];
}

/** In the order they are tried: the more particular ones first, so "indie rock" is indie and "pop punk" punk. */
export const GENRES: readonly GenreColors[] = [
  { id: "kpop", label: "K-pop and J-pop", colors: ["#f07ec2", "#bd9ff2", "#7ae2c0", "#f9bb92"], names: ["k pop", "kpop", "j pop", "jpop", "c pop", "cpop", "korean pop", "city pop"] },
  { id: "lofi", label: "Lo-fi", colors: ["#d3999d", "#a496bf", "#d8c0a1", "#77b1b0"], names: ["lo fi", "lofi", "chillhop"] },
  { id: "dnb", label: "Drum and bass", colors: ["#abe355", "#31c3b5", "#4f91f2", "#fa934e"], names: ["drum and bass", "drum n bass", "dnb", "jungle", "breakbeat", "breaks", "neurofunk", "liquid funk"] },
  { id: "techno", label: "Techno", colors: ["#5cd0ea", "#c7e2f6", "#cae758", "#8c69ed"], names: ["techno", "minimal", "acid", "hardstyle", "industrial techno"] },
  { id: "house", label: "House", colors: ["#ef58a5", "#fa934e", "#5778df", "#f9bf60"], names: ["house", "garage", "uk garage", "2 step"] },
  { id: "ambient", label: "Ambient", colors: ["#9dd7d7", "#b8b0e1", "#8ab0ce", "#e3cead"], names: ["ambient", "new age", "drone", "downtempo", "chillout", "chill out", "meditation", "sleep"] },
  { id: "rnb", label: "R&B", colors: ["#d56a8f", "#a269c9", "#f7bf77", "#a85a99"], names: ["r and b", "rnb", "r n b", "rhythm and blues", "neo soul"] },
  { id: "latin", label: "Latin", colors: ["#fd7562", "#3ed0c8", "#fedc58", "#e849b0"], names: ["latin", "salsa", "reggaeton", "bachata", "cumbia", "bossa nova", "samba", "tango", "flamenco", "merengue", "mpb", "corridos"] },
  { id: "indie", label: "Indie and alternative", colors: ["#5ebdbc", "#e0c262", "#dd939c", "#a6c99f"], names: ["indie", "alternative", "alt", "shoegaze", "dream pop", "post rock", "britpop", "bedroom pop"] },
  { id: "metal", label: "Metal", colors: ["#a3b3c4", "#c8393a", "#f0772d", "#d0d8e5"], names: ["metal", "metalcore", "deathcore", "grindcore", "doom", "sludge", "djent", "industrial", "black metal"] },
  { id: "punk", label: "Punk", colors: ["#ef3cb3", "#9eeb50", "#f4e151", "#65d0dc"], names: ["punk", "hardcore", "emo", "post punk", "riot grrrl", "ska punk"] },
  { id: "hiphop", label: "Hip-hop", colors: ["#eebc4a", "#8b5dce", "#da4149", "#41c1ba"], names: ["hip hop", "hiphop", "rap", "trap", "drill", "grime", "boom bap"] },
  { id: "funk", label: "Soul and funk", colors: ["#f88a3d", "#f4c352", "#c65b48", "#31c8c9"], names: ["soul", "funk", "motown", "northern soul"] },
  { id: "disco", label: "Disco", colors: ["#f757bd", "#faca4b", "#58e0f6", "#9670ec"], names: ["disco", "nu disco", "italo"] },
  { id: "soundtrack", label: "Film and game music", colors: ["#50bdc9", "#f68c36", "#6891b4", "#f2cc7a"], names: ["soundtrack", "score", "film", "game", "video game", "anime", "musical", "ost", "cinematic"] },
  { id: "gospel", label: "Gospel", colors: ["#f8ca65", "#f1ebd5", "#9267ca", "#88c7e9"], names: ["gospel", "christian", "worship", "spiritual", "ccm", "hymn", "hymns"] },
  { id: "classical", label: "Classical", colors: ["#efdcb1", "#aa3f4e", "#4d916b", "#6e96c2"], names: ["classical", "baroque", "opera", "orchestral", "symphony", "symphonic", "chamber", "choral", "romantic era"] },
  { id: "jazz", label: "Jazz", colors: ["#f3ae58", "#3c73c5", "#d0878c", "#e8cf83"], names: ["jazz", "bebop", "swing", "big band", "fusion"] },
  { id: "blues", label: "Blues", colors: ["#4d73d8", "#52a5ea", "#8cb1c5", "#f7ab5d"], names: ["blues"] },
  { id: "country", label: "Country", colors: ["#eccd8c", "#d06d3d", "#528bc0", "#9ebc8f"], names: ["country", "americana", "bluegrass", "honky tonk", "western"] },
  { id: "folk", label: "Folk", colors: ["#8caa6e", "#e6b55d", "#cb7a5b", "#91cfe5"], names: ["folk", "singer songwriter", "acoustic", "celtic", "traditional"] },
  { id: "reggae", label: "Reggae", colors: ["#4db956", "#f7cd3a", "#e6443a", "#5dcbd1"], names: ["reggae", "dub", "dancehall", "ska", "roots"] },
  { id: "rock", label: "Rock", colors: ["#e24a3f", "#faaa51", "#87a1bd", "#e9dcc8"], names: ["rock", "grunge", "psychedelic", "rock and roll", "rockabilly", "garage rock"] },
  { id: "pop", label: "Pop", colors: ["#f969b1", "#fe8c7a", "#5cc5f7", "#f9df5c"], names: ["pop", "synthpop", "synth pop", "electropop", "schlager"] },
  { id: "electronic", label: "Electronic", colors: ["#3adaf2", "#4c87f8", "#9464ee", "#e964c9"], names: ["electronic", "electronica", "edm", "electro", "trance", "dubstep", "synthwave", "idm", "dance", "trip hop", "future bass"] },
];

/** Lower case, accents off, "&" as "and", everything else that isn't a letter or a digit a single space. */
export function simple(name: string): string {
  return ` ${name
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[^a-z0-9]+/g, " ")
    .trim()} `;
}

/** The colors of the first of `names` (most important first) that one of the 25 genres knows; null when none does. */
export function genreOf(names: readonly (string | null | undefined)[]): GenreColors | null {
  for (const name of names) {
    if (!name) continue;
    const text = simple(name);
    if (text.length < 3) continue;
    for (const genre of GENRES) if (genre.names.some((n) => text.includes(` ${n} `))) return genre;
  }
  return null;
}
