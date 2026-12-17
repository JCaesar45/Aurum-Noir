import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * Summarises a waitlist CSV exported by the backend.
 *
 *   python3 server/app.py export > data/waitlist.csv
 *   java analytics/WaitlistReport.java data/waitlist.csv
 */
public final class WaitlistReport {

    private static final Pattern EMAIL = Pattern.compile("^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$");
    private static final Pattern FINISH = Pattern.compile("\"finish\"\\s*:\\s*\"([^\"]+)\"");
    private static final Pattern STRAP = Pattern.compile("\"strap\"\\s*:\\s*\"([^\"]+)\"");

    record Row(String email, String config, String createdAt) {}

    /** Minimal RFC 4180 line parser: quoted fields, doubled quotes, commas inside quotes. */
    static List<String> parseLine(String line) {
        List<String> out = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        boolean quoted = false;
        for (int i = 0; i < line.length(); i++) {
            char ch = line.charAt(i);
            if (quoted) {
                if (ch == '"' && i + 1 < line.length() && line.charAt(i + 1) == '"') {
                    cur.append('"');
                    i++;
                } else if (ch == '"') {
                    quoted = false;
                } else {
                    cur.append(ch);
                }
            } else if (ch == '"') {
                quoted = true;
            } else if (ch == ',') {
                out.add(cur.toString());
                cur.setLength(0);
            } else {
                cur.append(ch);
            }
        }
        out.add(cur.toString());
        return out;
    }

    static String capture(Pattern p, String text) {
        Matcher m = p.matcher(text);
        return m.find() ? m.group(1) : null;
    }

    static Map<String, Long> tally(List<String> values) {
        return values.stream()
                .filter(v -> v != null)
                .collect(Collectors.groupingBy(v -> v, TreeMap::new, Collectors.counting()));
    }

    static void print(String title, Map<String, Long> counts, int limit) {
        System.out.println("\n" + title);
        if (counts.isEmpty()) {
            System.out.println("  (none)");
            return;
        }
        counts.entrySet().stream()
                .sorted(Map.Entry.<String, Long>comparingByValue().reversed().thenComparing(Map.Entry.comparingByKey()))
                .limit(limit)
                .forEach(e -> System.out.printf(Locale.ROOT, "  %-28s %d%n", e.getKey(), e.getValue()));
    }

    public static void main(String[] args) throws IOException {
        if (args.length != 1) {
            System.err.println("usage: java analytics/WaitlistReport.java <waitlist.csv>");
            System.exit(2);
        }
        List<String> lines = Files.readAllLines(Path.of(args[0]), StandardCharsets.UTF_8);
        List<Row> rows = new ArrayList<>();
        int invalid = 0;
        for (int i = 1; i < lines.size(); i++) { // skip header
            if (lines.get(i).isBlank()) continue;
            List<String> f = parseLine(lines.get(i));
            if (f.size() < 3 || !EMAIL.matcher(f.get(0).trim()).matches()) {
                invalid++;
                continue;
            }
            rows.add(new Row(f.get(0).trim().toLowerCase(Locale.ROOT), f.get(1), f.get(2)));
        }

        long unique = rows.stream().map(Row::email).distinct().count();
        System.out.printf(Locale.ROOT, "Waitlist report%n  entries read   %d%n  unique emails  %d%n  duplicates     %d%n  invalid rows   %d%n",
                rows.size() + invalid, unique, rows.size() - unique, invalid);

        print("Top email domains",
                tally(rows.stream().map(r -> r.email().substring(r.email().indexOf('@') + 1)).toList()), 5);
        print("Requested finishes", tally(rows.stream().map(r -> capture(FINISH, r.config())).toList()), 10);
        print("Requested straps", tally(rows.stream().map(r -> capture(STRAP, r.config())).toList()), 10);

        rows.stream().map(Row::createdAt).max(Comparator.naturalOrder())
                .ifPresent(t -> System.out.println("\nLatest signup: " + t));
    }
}
