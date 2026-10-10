using UnityEngine;

namespace Game.Player
{
    [RequireComponent(typeof(Rigidbody))]
    public class PlayerMovement : MonoBehaviour
    {
        [SerializeField] private float _speed = 5f;
        private Rigidbody _body;
        private Vector2 _input;

        public float Speed => _speed;

        private void Awake()
        {
            _body = GetComponent<Rigidbody>();
        }

        private void FixedUpdate()
        {
            _body.velocity = new Vector3(_input.x, 0f, _input.y) * _speed;
        }

        public void SetInput(Vector2 value)
        {
            _input = value;
        }
    }
}
