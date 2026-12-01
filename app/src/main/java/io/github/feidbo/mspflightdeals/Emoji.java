package io.github.feidbo.mspflightdeals;

import java.util.HashMap;
import java.util.Map;

/** A little fun: an emoji per destination (city first, then country flag). Keep in sync with app.html. */
final class Emoji {
    private static final Map<String, String> CITY = new HashMap<>();
    private static final Map<String, String> COUNTRY = new HashMap<>();

    static {
        String[] c = {"DEN", "🏔️", "SLC", "🏔️", "BZN", "🏔️", "JAC", "🏔️", "MSY", "🎷", "LAX", "🌴", "SAN", "🌴", "MIA", "🏖️", "FLL", "🏖️",
                "TPA", "🏖️", "RSW", "🏖️", "MCO", "🎢", "LAS", "🎰", "SEA", "☕", "PDX", "🌲", "EUG", "🌲", "ATL", "🍑", "AUS", "🎸",
                "BNA", "🎸", "MEM", "🎸", "PHX", "🌵", "TUS", "🌵", "CHS", "🌳", "SAV", "🌳", "SFO", "🌉", "BOS", "🦞", "PIT", "🌉",
                "CHI", "🌭", "ORD", "🌭", "MDW", "🌭", "JFK", "🗽", "LGA", "🗽", "EWR", "🗽", "HNL", "🌺", "OGG", "🌺", "KOA", "🌺",
                "ANC", "🐻", "SAT", "🤠", "DFW", "🤠", "IAH", "🤠", "HOU", "🤠", "DCA", "🏛️", "IAD", "🏛️", "PHL", "🔔", "AVL", "⛰️", "CLT", "🏁", "DTW", "🚗"};
        for (int i = 0; i < c.length; i += 2) CITY.put(c[i], c[i + 1]);
        String[] k = {"France", "🇫🇷", "Mexico", "🇲🇽", "Canada", "🇨🇦", "Iceland", "🇮🇸", "Norway", "🇳🇴", "Sweden", "🇸🇪", "Denmark", "🇩🇰",
                "Finland", "🇫🇮", "Netherlands", "🇳🇱", "United Kingdom", "🇬🇧", "Ireland", "🇮🇪", "Spain", "🇪🇸", "Portugal", "🇵🇹",
                "Italy", "🇮🇹", "Germany", "🇩🇪", "Switzerland", "🇨🇭", "Austria", "🇦🇹", "Belgium", "🇧🇪", "Greece", "🇬🇷", "Japan", "🇯🇵",
                "South Korea", "🇰🇷", "Thailand", "🇹🇭", "Bahamas", "🇧🇸", "Jamaica", "🇯🇲", "Costa Rica", "🇨🇷", "Dominican Republic", "🇩🇴",
                "Puerto Rico", "🇵🇷", "Aruba", "🇦🇼", "Colombia", "🇨🇴", "Peru", "🇵🇪", "Brazil", "🇧🇷", "Argentina", "🇦🇷", "Belize", "🇧🇿",
                "Guatemala", "🇬🇹", "United States", "🇺🇸"};
        for (int i = 0; i < k.length; i += 2) COUNTRY.put(k[i], k[i + 1]);
    }

    private Emoji() {}

    static String forPlace(String code, String country) {
        String e = CITY.get(code);
        if (e != null) return e;
        e = COUNTRY.get(country);
        return e != null ? e : "✈️";
    }
}
