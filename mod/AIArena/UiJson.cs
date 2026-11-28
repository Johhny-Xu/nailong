using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
namespace AIArena
{
    // UI JSON values can contain nested JSON, escaped quotes, brackets, and pipes.
    internal static class UiJson
    {
        static void Space(string s, ref int i) { while (i < s.Length && char.IsWhiteSpace(s[i])) i++; }
        static int End(string s, int start)
        {
            int i = start;
            if (i >= s.Length) return i;
            if (s[i] == '"')
            {
                for (i++; i < s.Length; i++) { if (s[i] == '\\') { i++; continue; } if (s[i] == '"') return i + 1; }
                return i;
            }
            if (s[i] == '{' || s[i] == '[')
            {
                char close = s[i] == '{' ? '}' : ']'; i++;
                while (i < s.Length)
                {
                    Space(s, ref i); if (i >= s.Length) break;
                    if (s[i] == close) return i + 1;
                    if (s[i] == ',' || s[i] == ':') { i++; continue; }
                    int next = End(s, i); i = next > i ? next : i + 1;
                }
                return i;
            }
            while (i < s.Length && ",]}:".IndexOf(s[i]) < 0 && !char.IsWhiteSpace(s[i])) i++;
            return i;
        }
        public static string Member(string s, string key)
        {
            if (string.IsNullOrEmpty(s)) return "";
            int i = 0; Space(s, ref i); if (i >= s.Length || s[i++] != '{') return "";
            while (i < s.Length)
            {
                Space(s, ref i); if (i >= s.Length || s[i] == '}') break;
                if (s[i] == ',') { i++; continue; }
                int end = End(s, i); string name = Decode(s.Substring(i, end - i)); i = end;
                Space(s, ref i); if (i >= s.Length || s[i++] != ':') break;
                Space(s, ref i); end = End(s, i);
                if (name == key) return s.Substring(i, end - i);
                i = end;
            }
            return "";
        }
        public static string Pick(string s, string key) { return Decode(Member(s, key)); }
        public static List<string> Array(string s)
        {
            var result = new List<string>(); int i = 0;
            if (string.IsNullOrEmpty(s)) return result;
            Space(s, ref i); if (i >= s.Length || s[i++] != '[') return result;
            while (i < s.Length)
            {
                Space(s, ref i); if (i >= s.Length || s[i] == ']') break;
                if (s[i] == ',') { i++; continue; }
                int end = End(s, i); if (end <= i) break;
                result.Add(s.Substring(i, end - i)); i = end;
            }
            return result;
        }
        public static string Decode(string s)
        {
            if (string.IsNullOrEmpty(s) || s == "null") return "";
            if (s[0] != '"') return s;
            var b = new StringBuilder();
            for (int i = 1; i < s.Length - 1; i++)
            {
                char c = s[i]; if (c != '\\') { b.Append(c); continue; }
                if (++i >= s.Length - 1) break; c = s[i];
                if (c == 'u' && i + 4 < s.Length && int.TryParse(s.Substring(i + 1, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out int n)) { b.Append((char)n); i += 4; }
                else b.Append(c == 'n' ? '\n' : c == 'r' ? '\r' : c == 't' ? '\t' : c == 'b' ? '\b' : c == 'f' ? '\f' : c);
            }
            return b.ToString();
        }
    }
}
