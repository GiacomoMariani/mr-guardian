using System.Collections.Generic;
using UnityEngine;

public class EnemySpawner : MonoBehaviour
{
    public List<GameObject> Enemies = new List<GameObject>();
    public Vector3 Offset = new Vector3(0f, 1f, 0f);
    public int Limit = 10; // how many at once
    [SerializeField] private GameObject _prefab;
    [SerializeField] private Health _player;

    void OnEnable()
    {
        _player.Died += StopSpawning;
    }

    void Update()
    {
        var alive = new List<GameObject>();
        foreach (var enemy in Enemies) { if (enemy != null) { alive.Add(enemy); } }
        var body = GetComponent<Rigidbody>();
        body.AddForce(Offset);
    }

    void SpawnWave(int count, float delay, Vector3 center, float radius, bool elite, string tag)
    {
        for (int i = 0; i < count; i++) { Enemies.Add(Instantiate(_prefab)); }
    }

    void StopSpawning() { enabled = false; }
}
