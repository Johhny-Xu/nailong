using System;
using System.Collections.Generic;
using I2.Loc;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    internal static class NativePromptDiagnostics
    {
        [Serializable] sealed class Entry { public string term, path, text, parentComponents; public bool active; public float alpha; }
        static string Path(Transform node)
        {
            string path = node.name;
            while (node.parent != null) { node = node.parent; path = node.name + "/" + path; }
            return path;
        }
        static string Components(Transform node)
        {
            var result = new List<string>();
            for (int depth = 0; node != null && depth < 3; depth++, node = node.parent)
            {
                var types = new List<string>();
                foreach (var component in node.GetComponents<Component>()) if (component != null) types.Add(component.GetType().Name);
                result.Add(node.name + ":" + string.Join(",", types));
            }
            return string.Join(" / ", result);
        }
        internal static string Describe()
        {
            var result = new List<string>();
            foreach (var local in Resources.FindObjectsOfTypeAll<Localize>())
            {
                if (!local.gameObject.scene.IsValid() || (local.mTerm ?? "").IndexOf("give up", StringComparison.OrdinalIgnoreCase) < 0) continue;
                var text = local.GetComponent<Text>();
                result.Add(JsonUtility.ToJson(new Entry { term = local.mTerm, path = Path(local.transform), text = text != null ? text.text : "", active = local.gameObject.activeInHierarchy,
                    alpha = text != null ? text.canvasRenderer.GetAlpha() : -1, parentComponents = Components(local.transform.parent) }));
            }
            foreach (var text in Resources.FindObjectsOfTypeAll<Text>())
            {
                if (!text.gameObject.scene.IsValid() || !text.gameObject.activeInHierarchy || text.GetComponentInParent<InputField>() != null || text.text == null || (!text.text.Contains("放弃") && !text.text.Contains("按住"))) continue;
                result.Add(JsonUtility.ToJson(new Entry { term = "rendered-text", path = Path(text.transform), text = text.text, active = text.isActiveAndEnabled,
                    alpha = text.canvasRenderer.GetAlpha(), parentComponents = Components(text.transform.parent) }));
            }
            return "[" + string.Join(",", result) + "]";
        }
    }
}
