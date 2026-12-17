using System;

namespace Acme.Models;

/// <summary>
/// A user of the system.
/// </summary>
[Serializable]
public class User
{
    public const int MaxNameLength = 64;
    public static readonly string Anonymous = "anon";

    public int Id { get; set; }
    public string Name { get; set; }

    public User(int id, string name)
    {
        Id = id;
        Name = name;
    }

    /// <summary>Returns a display label.</summary>
    /// <returns>The label.</returns>
    public string Label() => $"{Id}:{Name}";

    public virtual void Rename(string name)
    {
        Name = name;
    }

    ~User() { }
}

public enum Role
{
    Admin,
    Guest
}
