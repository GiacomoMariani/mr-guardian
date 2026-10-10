using System;
using UnityEngine;

public class ScoreCounter : MonoBehaviour
{
    public const int MaxScore = 9999;
    public event Action<int> Changed;
    public int Score { get; private set; }
    private float _playTime;

    private void Update()
    {
        _playTime += Time.deltaTime;
    }

    public void Add(int points)
    {
        Score += points;
        Changed?.Invoke(Score);
    }
}
