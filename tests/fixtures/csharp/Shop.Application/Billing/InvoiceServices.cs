namespace Shop.Application.Billing;

public record SendInvoice(string Address);

public interface IInvoiceService
{
    Task SendAsync(SendInvoice input);
}

public class EmailInvoiceService : IInvoiceService
{
    public Task SendAsync(SendInvoice input)
    {
        if (string.IsNullOrEmpty(input.Address)) throw new ArgumentException("Address");
        return Task.CompletedTask;
    }
}

public class PostInvoiceService : IInvoiceService
{
    public Task SendAsync(SendInvoice input) => Task.CompletedTask;
}

public interface IExporter
{
    Task RunAsync();
}

public class CsvExporter : IExporter
{
    public Task RunAsync() => Task.CompletedTask;
}

public class PdfExporter : IExporter
{
    public Task RunAsync() => Task.CompletedTask;
}
