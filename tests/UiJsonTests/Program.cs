using System;
using System.Text.Json;
using AIArena;

static void Equal(string expected, string actual)
{
    if (expected != actual) throw new Exception("UI JSON value mismatch");
}
var thought = "先看 ] } | 然后分析 \"落点\"\n下一行 🐍";
var json = JsonSerializer.Serialize(new { nested = new { attempts = 99 }, thought, attempts = 2, maxAttempts = 7,
    rows = new[] { "蛇爷|RUNNING|尝试 2/7", "熊猫|THINKING|" + thought } });
Equal(thought, UiJson.Pick(json, "thought"));
Equal("2", UiJson.Pick(json, "attempts"));
Equal("7", UiJson.Pick(json, "maxAttempts"));
Equal("熊猫|THINKING|" + thought, UiJson.Decode(UiJson.Array(UiJson.Member(json, "rows"))[1]));
Equal("", UiJson.Pick(json, "missing"));
Equal("", UiJson.Pick("{\"broken\"", "broken"));
Console.WriteLine("UI JSON: nested fields, escaped content, unicode and attempt values passed.");
