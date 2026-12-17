require_relative 'user'

module Acme
  # Finds users.
  class Service < Base
    def find(name)
      helper(name)
    end

    def helper(name)
      User.build(name)
    end
  end
end

def top(a)
  puts a
end
