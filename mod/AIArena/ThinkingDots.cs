using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>Three lightweight, unscaled activity dots; no strings or textures per frame.</summary>
    internal sealed class ThinkingDots : MaskableGraphic
    {
        float nextFrame;
        internal float Frame { get; private set; }

        protected override void Awake() { base.Awake(); raycastTarget = false; }
        void Update()
        {
            if (Time.unscaledTime < nextFrame) return;
            nextFrame = Time.unscaledTime + 1f / 24;
            Frame = Time.unscaledTime;
            SetVerticesDirty();
        }
        protected override void OnPopulateMesh(VertexHelper mesh)
        {
            mesh.Clear();
            for (int i = 0; i < 3; i++)
            {
                float wave = Mathf.Max(0, Mathf.Sin(Frame * 6 - i * .8f));
                var center = new Vector2((i - 1) * 15, wave * 5 - 2);
                float radius = 3.8f + wave * .7f;
                Circle(mesh, center, radius + 1.6f, PartyArt.Paper);
                Color tint = color; tint.a *= .45f + wave * .55f;
                Circle(mesh, center, radius, tint);
            }
        }
        static void Circle(VertexHelper mesh, Vector2 center, float radius, Color tint)
        {
            const int sides = 16;
            int start = mesh.currentVertCount;
            mesh.AddVert(center, tint, Vector2.zero);
            for (int i = 0; i <= sides; i++)
            {
                float angle = i * Mathf.PI * 2 / sides;
                mesh.AddVert(center + new Vector2(Mathf.Cos(angle), Mathf.Sin(angle)) * radius, tint, Vector2.zero);
                if (i > 0) mesh.AddTriangle(start, start + i, start + i + 1);
            }
        }
    }
}
