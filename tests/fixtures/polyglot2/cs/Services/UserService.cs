using System;
using System.Collections.Generic;
using Acme.Models;

namespace Acme.Services
{
    public interface IUserService
    {
        User Find(string name);
        void Save(User user);
    }

    /// <summary>
    /// In-memory user service.
    /// </summary>
    public class UserService : IUserService
    {
        private readonly List<User> _users = new List<User>();

        // Looks a user up by name.
        public User Find(string name)
        {
            return _users.Find(u => u.Name == name);
        }

        public void Save(User user)
        {
            _users.Add(user);
            Audit.Log(user.Label());
        }

        public static T Pick<T>(IEnumerable<T> items) where T : class
        {
            return null;
        }

        public struct Stats
        {
            public int Count;
        }
    }

    public record Person(string Name, int Age);

    public delegate void Handler(User u);

    internal static class Audit
    {
        public static void Log(string message) { Console.WriteLine(message); }
    }
}
