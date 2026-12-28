namespace Shop.Domain;

public interface IRepository<T>
{
    Task<T> GetAsync(Guid id);
    Task SaveAsync(object value);
}

public class Repository<T> : IRepository<T>
{
    public Task<T> GetAsync(Guid id) => Task.FromResult(default(T));

    public Task SaveAsync(object value)
    {
        if (value is null) throw new ArgumentNullException();
        return Task.CompletedTask;
    }
}
